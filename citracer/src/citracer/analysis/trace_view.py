"""Small, read-only Markdown projection of an exported TIR. No trace analysis."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path

from citracer.analysis.trace_ir import display, md_table
from citracer.analysis.trace_ir_schema import TABLE_COLUMNS


TABLES = ("gac", "paths", "coordinators", "workers", "tasks", "transfers", "settings",
          "distributions", "operators", "relations", "bindings")
NUMBERS = {
    "output_rows", "duration_ms", "temp_written_bytes", "temp_written_blocks",
    "coordinator_shared_by_paths", "fdw_emitted_rows", "fdw_bytes",
    "fetched_rows", "local_rescan_count", "fetch_utilization", "replay_factor",
    "coordinator_output_rows", "worker_base_rows", "worker_to_output_ratio",
    "remote_task_count", "remote_tasks_with_unique_statement", "planned_task_count",
    "base_rows", "base_rows_share", "statement_count", "payload_bytes", "bytes",
    "n", "known_n", "total", "max_share",
}
JSON_FIELDS = {"fdw_bytes_measurement", "properties", "evidence", "attributes", "observed_worker_execution_ids"}
GAC_FIELDS = ("plan_id", "owner_node_id", "output_rows", "duration_ms", "timing_source",
              "temp_written_bytes", "temp_written_blocks")
PATH_FIELDS = ("path_id", "region", "coordinator_id", "attribution",
               "coordinator_shared_by_paths", "fdw_emitted_rows", "fdw_bytes",
               "fdw_bytes_measurement", "coordinator_output_rows", "worker_base_rows",
               "worker_to_output_ratio", "worker_base_rows_scope", "remote_sql")
STATUS = {
    "direct_scope": "Direktni task opseg",
    "shared_coordinator": "Zajednicka naredba",
    "partial_scope": "Djelimican opseg",
    "unresolved": "Nerazrijesena pripadnost",
}
DISPLAY_CATEGORIES = {
    "input_kind": {"base_relation": "Osnovne tabele", "intermediate_result": "Medjurezultat",
                   "base_and_intermediate": "Tabele i medjurezultati", "unknown": "Nepoznato"},
    "task_plan_coverage": {"matched_observed_remote_tasks": "Opazeni taskovi povezani",
                           "partial_or_group_scoped": "Djelimicno ili grupno",
                           "no_remote_task_boundary": "Nema direktne udaljene granice"},
    "measurement_binding": {"unique_worker_statement": "Jednoznacna",
                            "not_uniquely_measured": "Nije jednoznacna"},
    "aggregation_status": {"observed_statements_only": "Opazena izvrsenja",
                           "nested_statements_not_additive": "Ugnijezdeno, nije aditivno"},
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_tir(source):
    manifest = json.loads((source / "manifest.json").read_text())
    tables = {}
    for name in TABLES:
        path = source / f"{name}.csv"
        if sha(path) != manifest["sha256"].get(path.name):
            raise ValueError(f"TIR checksum mismatch: {path.name}")
        with path.open(newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != TABLE_COLUMNS[name]:
                raise ValueError(f"TIR column mismatch: {name}")
            rows = []
            for raw in reader:
                row = {k: None if v == "" else v for k, v in raw.items()}
                for key in JSON_FIELDS & row.keys():
                    if row[key] is not None:
                        row[key] = json.loads(row[key])
                for key in NUMBERS & row.keys():
                    if row[key] is not None:
                        row[key] = json.loads(row[key])
                        if (type(row[key]) not in (int, float)
                                or not math.isfinite(row[key]) or row[key] < 0):
                            raise ValueError(f"Invalid nonnegative TIR number: {name}.{key}")
                rows.append(row)
            tables[name] = rows
    return tables, manifest


def worker_summary(tables, coordinator):
    """Use existing shares only when one comparable population is visible."""
    cid = coordinator["coordinator_id"]
    workers = [w for w in tables["workers"] if w["coordinator_id"] == cid]
    identities = {w["worker"] for w in workers if w["worker"]}
    result = {"observed_worker_count": len(identities) if workers and all(w["worker"] for w in workers) else None,
              "max_worker_base_share": None, "distribution_status": "unavailable"}
    if not workers:
        return result
    if any(w["phase_id"] != coordinator["plan_id"] or w["group_id"] is not None
           or w["input_kind"] != "base_relation" or w["attribution"] != "attributed"
           for w in workers):
        result["distribution_status"] = "multiple_or_non_direct_scopes"
        return result
    populations = [d for d in tables["distributions"] if d["coordinator_id"] == cid
                   and d["phase_id"] == coordinator["plan_id"] and d["group_id"] is None
                   and d["input_kind"] == "base_relation" and d["metric"] == "base_rows"]
    if (len(populations) != 1 or len(workers) != len(identities)
            or any(w["aggregation_status"] != "observed_statements_only" for w in workers)):
        return result
    d = populations[0]
    if d["known_n"] != d["n"] or d["n"] != len(identities) or any(w["base_rows"] is None for w in workers):
        result["distribution_status"] = "partial_measurements"
    elif d["total"] == 0:
        result["distribution_status"] = "zero_total"
    elif (d["total"] is not None and d["total"] > 0 and d["max_share"] is not None
          and 0 <= d["max_share"] <= 1):
        result.update(max_worker_base_share=d["max_share"], distribution_status="observed_population")
    return result


def coordinator_role(tables, coordinator):
    """Describe only operators above a Citus boundary in the same saved plan."""
    ops = {o["operator_id"]: o for o in tables["operators"] if o["plan_id"] == coordinator["plan_id"]}
    boundary_ids = {oid for oid, o in ops.items() if o["operator_type"] == "Custom Scan"
                    and (o.get("properties") or {}).get("Custom Plan Provider") == "Citus Adaptive"}
    result = {"status": "unknown", "label": "Plan nije dovoljno odredjen", "operator_ids": []}
    if not boundary_ids:
        return result
    parents = defaultdict(list)
    for edge in tables["relations"]:
        if (edge["graph"] == "operator_execution_graph" and edge["relation"] == "plan_child"
                and edge["source"] in ops and edge["target"] in ops
                and (ops[edge["target"]].get("properties") or {}).get("Parent Relationship")
                not in {"InitPlan", "SubPlan"}):
            parents[edge["target"]].append(edge["source"])
    ancestors = set()
    pending = list(boundary_ids)
    while pending:
        for parent in parents[pending.pop()]:
            if parent not in ancestors:
                ancestors.add(parent)
                pending.append(parent)
    root = coordinator["root_operator_id"]
    if root not in boundary_ids and root not in ancestors:
        return result
    result["operator_ids"] = sorted(ancestors | boundary_ids)
    if root in boundary_ids:
        result.update(status="citus_root", label="Citus izvrsilac")
    else:
        kinds = sorted({ops[oid]["operator_type"] for oid in ancestors - boundary_ids})
        result.update(status="local_above_citus", label=" + ".join(kinds) + " iznad Citusa")
    return result


def task_concentration(tables, coordinator):
    """Compare one task to its complete, uniquely measured direct task scope."""
    result = {"status": "not_comparable", "maximum_base_rows": None, "total_base_rows": None,
              "max_task_base_share": None, "task_ids": []}
    if (coordinator.get("worker_base_rows_scope") != "complete_direct_remote_tasks"
            or coordinator.get("task_plan_coverage") != "matched_observed_remote_tasks"):
        return result
    tasks = [t for t in tables["tasks"] if t["coordinator_id"] == coordinator["coordinator_id"]
             and t["phase_id"] == coordinator["plan_id"]]
    if (not tasks or len(tasks) != coordinator["remote_task_count"]
            or len(tasks) != coordinator["planned_task_count"]):
        return result
    execution_ids = []
    for t in tasks:
        executions = t.get("observed_worker_execution_ids") or []
        if (t["execution_site"] != "worker" or t["input_kind"] != "base_relation"
                or t["measurement_binding"] != "unique_worker_statement"
                or t["base_rows"] is None or len(executions) != 1):
            return result
        execution_ids.extend(executions)
    if len(set(execution_ids)) != len(tasks) or len({t["task_id"] for t in tasks}) != len(tasks):
        return result
    total = sum(t["base_rows"] for t in tasks)
    if total != coordinator["worker_base_rows"]:
        return result
    maximum = max(t["base_rows"] for t in tasks)
    result.update(status="complete_direct_tasks" if total > 0 else "zero_total",
                  maximum_base_rows=maximum, total_base_rows=total,
                  max_task_base_share=maximum / total if total > 0 else None,
                  task_ids=sorted(t["task_id"] for t in tasks if t["base_rows"] == maximum))
    return result


def ranked_task_groups(tasks):
    """Sort within the same plan/input scope, never mix missing with zero."""
    groups = defaultdict(list)
    for t in tasks:
        groups[(t.get("phase_id"), t.get("input_kind"))].append(t)
    def key(t):
        value = t.get("base_rows") if t.get("measurement_binding") == "unique_worker_statement" else None
        return (value is None, -value if value is not None else 0, t["task_id"])
    return [(scope, sorted(rows, key=key)) for scope, rows in sorted(groups.items(), key=lambda pair: str(pair[0]))]


def project(tables):
    if len(tables["gac"]) != 1:
        raise ValueError("Trace View requires exactly one GAC plan")
    paths = sorted(tables["paths"], key=lambda p: p["path_id"])
    if len({p["path_id"] for p in paths}) != len(paths):
        raise ValueError("Duplicate TIR path identity")
    coordinators = {c["coordinator_id"]: c for c in tables["coordinators"]}
    if len(coordinators) != len(tables["coordinators"]):
        raise ValueError("Duplicate TIR coordinator identity")
    references = Counter(p["coordinator_id"] for p in paths if p["coordinator_id"])
    labels = {cid: f"C{i}" for i, cid in enumerate(sorted(coordinators), 1)}
    summaries = {cid: {**worker_summary(tables, c), "remote_task_count": c["remote_task_count"],
                      "coordinator_role": coordinator_role(tables, c),
                      "task_concentration": task_concentration(tables, c)} for cid, c in coordinators.items()}
    groups = defaultdict(set)
    for b in tables["bindings"]:
        if b["group_id"]:
            groups[b["group_id"]].update((b.get("evidence") or {}).get("candidate_regional_execution_refs", []))
    result = []
    for i, p in enumerate(paths, 1):
        c = coordinators.get(p["coordinator_id"])
        candidate_cids = [
            cid for cid in (p.get("candidate_coordinator_ids") or [])
            if cid in coordinators
        ]
        multi_rescan_attributed = (
            p["attribution"] == "attributed"
            and c is None
            and bool(candidate_cids)
            and (p.get("coordinator_shared_by_paths") or 0) <= 1
        )
        row = {key: p.get(key) for key in PATH_FIELDS}
        byte_measurement = p.get("fdw_bytes_measurement") or {}
        row["fdw_bytes_status"] = byte_measurement.get("availability", "unavailable")
        if (row["fdw_bytes_status"] != "observed"
                or byte_measurement.get("value") != row["fdw_bytes"]):
            row["fdw_bytes"] = None
        row.update(label=f"F{i}", coordinator_label=labels.get(p["coordinator_id"]),
                   task_plan_coverage=c.get("task_plan_coverage") if c else None)
        if p["attribution"] != "attributed" or (c is None and not multi_rescan_attributed):
            status = "unresolved"
            row["coordinator_output_rows"] = None
        elif (not multi_rescan_attributed
              and max(references[p["coordinator_id"]], p.get("coordinator_shared_by_paths") or 0) > 1):
            status = "shared_coordinator"
        elif (p.get("worker_base_rows_scope") == "complete_direct_remote_tasks"
              and p.get("worker_base_rows") is not None):
            status = "direct_scope"
        else:
            status = "partial_scope"
        if status != "direct_scope":
            row["worker_base_rows"] = row["worker_to_output_ratio"] = None
        row["view_status"] = status
        row["coordinator_summary"] = summaries.get(p["coordinator_id"]) if status != "unresolved" else None
        row["shared_work_group_ids"] = sorted(g for g, candidates in groups.items() if p["coordinator_id"] in candidates)
        result.append(row)
    return {"schema": "citracer-trace-view-v2",
            "gac": {k: tables["gac"][0].get(k) for k in GAC_FIELDS}, "paths": result,
            "shared_work_groups": [{"group_id": g, "candidate_coordinator_ids": sorted(candidates)}
                                   for g, candidates in sorted(groups.items())],
            "fdw_total": {"value": None, "reason": "disjoint_byte_scopes_not_proven_by_view"}}


def export_view(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError("Trace View output and TIR source must be separate directories")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Trace View output must be empty to avoid stale detail files")
    tables, source_manifest = load_tir(source)
    view = project(tables)
    output.mkdir(parents=True, exist_ok=True)
    rel = Path(os.path.relpath(source, output)).as_posix()
    def link(name):
        return f"[{name}]({rel}/{name})"
    def table(rows, columns):
        rounded = [{k: (round(v, 3) if isinstance(v, float) else
                       DISPLAY_CATEGORIES.get(k, {}).get(v, v) if isinstance(v, str) else v)
                    for k, v in r.items()} for r in rows]
        return md_table(rounded, columns) if rows else "Nema zapisa u ovoj TIR projekciji."
    def percentage(value):
        return f"{100 * value:.1f}%".replace(".", ",") if value is not None else "?"
    coord_labels = {c["coordinator_id"]: f"C{i}" for i, c in
                    enumerate(sorted(tables["coordinators"], key=lambda c: c["coordinator_id"]), 1)}
    group_labels = {g["group_id"]: f"G{i}" for i, g in enumerate(view["shared_work_groups"], 1)}
    front = []
    for p in view["paths"]:
        label = p["coordinator_label"]
        summary = p["coordinator_summary"] or {}
        n_tasks, n_workers = summary.get("remote_task_count"), summary.get("observed_worker_count")
        share = summary.get("max_worker_base_share")
        group_links = ", ".join(f"[{group_labels[g]}]({group_labels[g]}.md)" for g in p["shared_work_group_ids"])
        front.append({**p, "label": f"[{p['label']}]({p['label']}.md)",
                      "path_region": f"[{p['label']}]({p['label']}.md) / {p['region']}",
                      "coordinator": f"[{label}]({label}.md)" if label else None,
                      "tasks_workers": f"{n_tasks if n_tasks is not None else '?'} / {n_workers if n_workers is not None else '?'}",
                      "largest_share": percentage(share),
                      "role": summary.get("coordinator_role", {}).get("label"),
                      "status": STATUS[p["view_status"]] +
                      (f" / zajednicki rad {group_links}" if group_links else "") +
                      (" / FDW bajtovi nisu dostupni" if p["fdw_bytes"] is None else "")})
        details = [f"# Putanja {p['label']}", "[Pregled](README.md)",
                   f"Identitet putanje: `{p['path_id']}`. Region: `{p['region']}`.",
                   f"Pripadnost: `{p['attribution']}`. Opseg: {STATUS[p['view_status']]}. "
                   f"Pokrivenost task planova: `{p['task_plan_coverage']}`. "
                   f"Dostupnost FDW bajtova: `{p['fdw_bytes_status']}`."]
        if label:
            details.append(f"[Naredba {label}, worker raspodjela i taskovi]({label}.md). "
                           "Naredba ima jedan dokument. Grupno pripisani rad je odvojen u G stranici.")
        if group_links:
            details.append("Rad bez jednoznacne pripadnosti ovoj naredbi: " + group_links + ".")
        details.append("Raspodjela: `" + summary.get("distribution_status", "unavailable") + "`. "
                       "Broj workera odnosi se na opazene identitete, ne na istovremenu aktivnost ili cijeli klaster.")
        details += ["## SQL na koordinatoru", "```sql\n" + (p["remote_sql"] or "-- Nije sacuvan") + "\n```",
                    "## Izvor", link("paths.csv"),
                    "FDW redovi su redovi koje je Foreign Scan predao dalje na GAC-u, "
                    "ne svi primljeni ili lokalno odbaceni redovi. Izlaz koordinatora "
                    "ne mora biti u cijelosti potrosen."]
        (output / f"{p['label']}.md").write_text("\n\n".join(details) + "\n")
    for c in tables["coordinators"]:
        cid, label = c["coordinator_id"], coord_labels[c["coordinator_id"]]
        workers = [w for w in tables["workers"] if w["coordinator_id"] == cid]
        scope_keys = sorted({(w["phase_id"], w["group_id"], w["input_kind"]) for w in workers}, key=str)
        scopes = {key: f"S{i}" for i, key in enumerate(scope_keys, 1)}
        workers = [{**w, "scope_label": scopes[(w["phase_id"], w["group_id"], w["input_kind"])]}
                   for w in workers]
        tasks = [t for t in tables["tasks"] if t["coordinator_id"] == cid]
        transfers = [t for t in tables["transfers"] if t["coordinator_id"] == cid]
        settings = [s for s in tables["settings"] if s["statement_id"] == cid
                    and s["name"] in {"work_mem", "hash_mem_multiplier", "block_size",
                        "citus.max_adaptive_executor_pool_size", "citus.task_assignment_policy",
                        "citus.enable_repartition_joins"}]
        task_sections = []
        for (phase, input_kind), members in ranked_task_groups(tasks):
            task_sections += [f"Plan `{phase}`, ulaz `{input_kind}`: {len(members)} taskova.",
                table(members[:10], [("task_id", "Task"), ("execution_site", "Mjesto"),
                    ("worker", "Worker"), ("base_rows", "Osnovni redovi"),
                    ("payload_bytes", "Rezultat, B"), ("measurement_binding", "Veza mjerenja")])]
        role = coordinator_role(tables, c)
        concentration = task_concentration(tables, c)
        distribution = worker_summary(tables, c)
        contrast = "Udio najveceg taska nije dostupan za uporediv, potpun direktni task opseg."
        if concentration["max_task_base_share"] is not None:
            contrast = (f"Najveci pojedinacni task ima {display(concentration['maximum_base_rows'])} "
                        f"osnovnih emisija, odnosno {percentage(concentration['max_task_base_share'])} "
                        f"od {display(concentration['total_base_rows'])} u direktnom task opsegu.")
            if distribution["max_worker_base_share"] is not None:
                contrast = (f"Najveci worker udio je {percentage(distribution['max_worker_base_share'])}. " + contrast)
            contrast += " Worker udio i task udio opisuju razlicite nivoe raspodjele, ne CPU ni trajanje."
        role_explanation = ("Koordinatorski plan zavrsava Citus Adaptive izvrsiocem. "
            "Iznad njega nema zasebnog PostgreSQL operatora za dodatnu obradu rezultata. "
            "To ne znaci da koordinator samo prosljedjuje redove. Interni Citus rad, "
            "lokalni taskovi i materijalizacija nisu iskljuceni." if role["status"] == "citus_root" else
            "Prikazani su operatori iznad Citus granice u glavnom koordinatorskom planu. "
            "Njihovo prisustvo ne mjeri trosak obrade." if role["status"] == "local_above_citus" else
            "Nema dovoljno povezanih planskih dokaza za opis uloge. Ne zakljucujemo je iz W/izlaz.")
        related_groups = [g for g in view["shared_work_groups"] if cid in g["candidate_coordinator_ids"]]
        group_note = ("Dio worker rada pripisan je grupi naredbi, ne ovoj naredbi zasebno: " +
                      ", ".join(f"[{group_labels[g['group_id']]}]({group_labels[g['group_id']]}.md)"
                                for g in related_groups) + "." if related_groups else "")
        sections = [f"# Koordinatorska naredba {label}", "[Pregled](README.md)",
                    f"Identitet: `{cid}`. Plan: `{c['plan_id']}`. Korijen: `{c['root_type']}`.",
                    role_explanation,
                    "Dokazni operatori: "
                    + ", ".join(f"`{oid}`" for oid in role["operator_ids"]) + ". "
                    "Lokalni root temp: " + display(c.get("temp_written_blocks")) + " blokova.",
                    "Putanje: " + ", ".join(f"[{p['label']}]({p['label']}.md)" for p in view["paths"]
                                             if p["coordinator_id"] == cid),
                    table([c], [("remote_task_count", "Udaljeni taskovi"),
                                ("remote_tasks_with_unique_statement", "Jednoznacno povezani"),
                                ("task_plan_coverage", "Pokrivenost"),
                                ("worker_base_rows", "Osnovni worker redovi")]),
                    "Ovo nije potvrda svih internih Citus faza. Plan i brojac ostaju vezani "
                    "za konkretnu naredbu, ne za cijeli region.",
                    "## Worker naspram taska", contrast, group_note,
                    "## Workeri", table(workers, [("worker", "Worker"), ("scope_label", "Opseg"),
                        ("input_kind", "Ulaz"), ("base_rows", "Osnovni redovi"),
                        ("base_rows_share", "Udio"), ("temp_written_blocks", "Temp blokovi")]),
                    "Udjeli su preuzeti iz TIR-a za isti opseg, grupu i vrstu ulaza. "
                    "Ne spajaju se razlicite faze. Osnovni redovi su izlazi skenova poslije "
                    "filtera, ne svi pregledani redovi ni CPU rad.",
                    "\n".join(f"- {label}: plan `{key[0]}`, grupa `{key[1] or 'nije grupno'}`, ulaz `{key[2]}`."
                              for key, label in scopes.items()),
                    "## Taskovi", f"Opazeno {len(tasks)} taskova. "
                    "Do deset po planskom opsegu i vrsti ulaza, opadajuce po osnovnim redovima "
                    "jednoznacno povezanog izvrsenja. Nepoznate vrijednosti su na kraju, "
                    "izjednacene po identitetu. To je navigacijski poredak, ne lista uskih grla.",
                    *task_sections,
                    "Stvarni SQL i veze prema worker izvrsenjima: " + link("tasks.csv") + ".",
                    "## Transferi", f"Opazeno {len(transfers)} zapisa. Prikaz do prvih deset, bez rangiranja. "
                    + link("transfers.csv"),
                    table(transfers[:10], [("boundary_id", "Granica"), ("kind", "Vrsta"),
                        ("locality", "Lokalnost"), ("bytes", "Bajtovi")]),
                    "Bajtovi razlicitih vrsta nisu zbir mreze. Lokalni fragment nije mrezni promet.",
                    "## Postavke naredbe", table(settings, [("name", "Postavka"), ("setting", "Vrijednost")]),
                    "## Izvorni plan i ostali dokazi", f"{link('operators.csv')}, {link('statements.csv')}, "
                    f"{link('bindings.csv')} i {link('issues.csv')}. Plan se nalazi preko navedenog `plan_id`. "
                    "Grupni ili nerazrijeseni rad nije proizvoljno dodijeljen ovoj naredbi."]
        (output / f"{label}.md").write_text("\n\n".join(sections) + "\n")
    group_index = []
    for g in view["shared_work_groups"]:
        gid, label = g["group_id"], group_labels[g["group_id"]]
        candidates = ", ".join(f"[{coord_labels[c]}]({coord_labels[c]}.md)" if c in coord_labels else f"`{c}`"
                               for c in g["candidate_coordinator_ids"])
        group_index.append({"group": f"[{label}]({label}.md)", "candidates": candidates})
        workers = [w for w in tables["workers"] if w["group_id"] == gid]
        (output / f"{label}.md").write_text(f"# Zajednicki rad {label}\n\n[Pregled](README.md)\n\n"
            f"Grupa: `{gid}`. Naredbe kandidati: {candidates}.\n\n"
            "Ovaj rad nije kopiran u njihove worker zbirove ili udjele. Udjeli ispod "
            "odnose se na grupu i isti planski opseg/vrstu ulaza.\n\n" +
            table(workers, [("worker", "Worker"), ("phase_id", "Planski opseg"),
                ("input_kind", "Ulaz"), ("base_rows", "Osnovni redovi"),
                ("base_rows_share", "Udio u grupi"), ("aggregation_status", "Obracun")]) +
            f"\n\n{link('bindings.csv')} i {link('workers.csv')} cuvaju izvorne veze.\n")
    main = ["# Trace View", "Jedno izvrsenje, sazet pregled. "
            "Putanje vode do naredbe koordinatora, zatim do workera i taskova. "
            "Ovo nije rangiranje uskih grla.", "## GAC", table([view["gac"]], [
                ("output_rows", "Izlazni redovi"), ("duration_ms", "Trajanje, ms"),
                ("temp_written_bytes", "Temp upis, B")]),
            "`?` znaci da trazeno mjerenje ili pripisivanje nije dostupno, ne nulu. "
            f"GAC temp u blokovima: `{view['gac']['temp_written_blocks']}`. "
            "Poznata nula blokova znaci nula bajtova. Za pozitivan broj treba velicina bloka "
            "tog backenda. Trajanje nije CPU vrijeme.",
            "## FDW putanje", table(front, [("path_region", "Putanja / region"),
                ("coordinator", "Naredba"), ("tasks_workers", "Taskovi / workeri"),
                ("largest_share", "Najveci worker udio"), ("fdw_bytes", "FDW, B"),
                ("worker_to_output_ratio", "W/izlaz"), ("role", "Koordinatorski plan"), ("status", "Opseg")]),
            "Taskovi su opazeni direktni udaljeni taskovi, workeri su opazeni identiteti "
            "pripisani naredbi. Ne oznacavaju broj istovremeno aktivnih procesa. "
            "Najveci udio odnosi se samo na jednu potpuno izmjerenu, pripisanu populaciju "
            "osnovnih worker emisija. Nije udio CPU-a ili vremena. Za jednog workera 100% nije dokaz skewa. "
            "Kod vise opsega ili zajednickog rada udio ostaje nepoznat, a detalji ostaju dostupni.",
            "## Izmjerene kolicine", table(front, [("label", "Putanja"),
                ("fdw_emitted_rows", "FDW redovi"), ("coordinator_output_rows", "Izlaz koord."),
                ("worker_base_rows", "Osnovni worker redovi")]),
            "Worker redovi broje koliko su redova osnovni skenovi predali nakon filtera. "
            "W/izlaz je taj broj podijeljen izlazom koordinatora, ne stepen pritiska "
            "niti dokaz da se redukcija desila na koordinatoru. Mjesto obrade provjerava se u planu. "
            "Za zajednicku naredbu nema kopiranja worker zbira u svaku granu. "
            "Ukupan FDW priliv nije sabran jer ovaj pogled ne dokazuje disjunktnost bajtovnih opsega.",
            "## Kontekst i granice", f"{link('context.json')} cuva kontekst tog snimka, "
            f"a {link('settings.csv')} postavke pojedinacnih naredbi. "
            "Tip hosta ili konfigurirana WAN latencija nisu mjerenje performansi. "
            "Nedostajuci historijski podaci nisu dopunjeni trenutnim postavkama infrastrukture.",
            f"{link('issues.csv')} cuva ogranicenja, ukljucujuci rad koji nije pripisan jednoj naredbi. "
            f"{link('README.md')} i {link('COLUMN-DICTIONARY.md')} vode do punog TIR-a."]
    if group_index:
        main[main.index("## Izmjerene kolicine"):main.index("## Izmjerene kolicine")] = [
            "## Zajednicki pripisan rad", table(group_index, [("group", "Grupa"), ("candidates", "Naredbe kandidati")]),
            "Grupni rad prikazan je jednom. Njegova raspodjela nije raspodjela svake putanje zasebno."]
    (output / "README.md").write_text("\n\n".join(main) + "\n")
    (output / "view.json").write_text(json.dumps(view, indent=2) + "\n")
    manifest = {"schema": view["schema"], "source_tir": str(source),
                "source_manifest_sha256": sha(source / "manifest.json"),
                "source_trace_sha256": source_manifest.get("source_sha256"),
                "source_files": {f"{t}.csv": sha(source / f"{t}.csv") for t in TABLES},
                "implementation_sha256": sha(Path(__file__)), "new_sql_executed": False,
                "files": {p.name: sha(p) for p in sorted(output.iterdir())
                          if p.is_file() and p.name != "manifest.json"}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return view


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tir", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    export_view(args.tir, args.output)


if __name__ == "__main__":
    main()
