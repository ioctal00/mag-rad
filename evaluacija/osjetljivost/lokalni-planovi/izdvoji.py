#!/usr/bin/env python3
"""Izvedi grane i pojedinačne lokalne zadatke iz novih tragova, bez pristupa bazi."""
import argparse
import gzip
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
INV = ROOT / "benchmarks/reprezentacije-v1/inventar"
sys.path[:0] = [str(ROOT / "citracer/src"), str(INV)]

from build_inventory import extract_one_trace, read_csv_rows, write_csv
from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.coordinator_accounting import build_coordinator_ledger
from citracer.analysis.repartition import replay_repartition_tasks
from citracer.core.sql import sql_hash


def check(ok, where):
    if not ok:
        raise ValueError(f"Neusaglašeni podaci za {where}")


def settings(backend, kb):
    values = {key: item["value"] for key, item in backend["effective_settings"].items()}
    check(values["work_mem"] == kb, "work_mem")
    check(values["block_size"] == "8192" and values["hash_mem_multiplier"] == "2",
          "veličinu bloka i memoriju za hash")
    return values


def check_trace(doc, old, run, query):
    label = run["oznaka"]
    state = doc["execution_state"]
    result = state["result_evidence"]
    check(doc["validation"]["valid"] and doc["validation"]["complete"], label)
    quality = doc["capture_context"]["instrumentation"]["capture_quality"]
    check(quality["status"] == "complete" and not doc["operator_execution_graph"]["issues"], label)
    check(all(issue["severity"] == "info" for issue in doc["intermediate_result_graph"]["issues"]),
          label)
    check(result["verification_strength"] == "strong", label)
    check(result["result_semantics"] == query["semantika"], label)
    check(result["result_sha256"] == old["result_sha256"] == run["rezultat_sha256"], label)
    check(result["result_row_count"] == int(run["redovi"]) == int(old["gac_output_rows"]), label)
    check(hashlib.sha256(query["sql"].encode()).hexdigest() == run["sql_sha256"], label)
    check(state["query_identity"]["normalized_sql_hash"] == sql_hash(query["sql"]), label)
    check(state["query_identity"]["logical_question_id"] == old["logical_question_id"], label)
    check(state["context"]["dataset"]["snapshot_id"] == "local86-" + run["profil"], label)

    # PostgreSQL prikazuje prosjek po petlji na dvije decimale. Pomoćni
    # procesi su već uključeni u zbir izvršenog operatora.
    for node in doc["operator_execution_graph"]["nodes"]:
        if not node["kind"].endswith("_operator"):
            continue
        op = node["attributes"]["properties"]
        loops = op["Citracer Exact Loops"]
        check(loops == op["Actual Loops"], (label, node["id"]))
        check(abs(op["Citracer Exact Rows"] - loops * op["Actual Rows"]) <= 0.005001 * loops,
              (label, node["id"]))

    ctx = doc["context_snapshot"]["content"]["postgres_settings_by_scope"]["target_backends"]
    gac = settings(ctx["gac"], old["gac_work_mem_kb"])
    for key, value in query["postavke"].items():
        if key != "work_mem":
            check(gac[key] == value, (label, key))
    check(ctx["regional"] and ctx["workers"], label)
    for backend in ctx["regional"] + ctx["workers"]:
        settings(backend, budget(old, backend["region"]))


def budget(old, region):
    # Samo jedno od deset okruženja korpusa ima različit budžet po regionima.
    if old["regional_work_mem_kb"] == "1024;4096":
        check(old["state_id"].startswith("shard-001:"), region)
        return "1024" if region == "eu" else "4096"
    return old["regional_work_mem_kb"]


def extract(doc, exec_row, paths, old_paths, label):
    graph = doc["operator_execution_graph"]
    nodes = {node["id"]: node["attributes"] for node in graph["nodes"]}
    edges = defaultdict(list)
    for edge in graph["edges"]:
        edges[edge["source"], edge["relation"]].append(edge["target"])

    def root(parent, relation):
        plan, = edges[parent, relation]
        prop = nodes[plan]["properties"]
        check(prop["Actual Loops"] > 0, (label, plan))
        value = prop["Temp Written Blocks"]
        check(isinstance(value, int) and value >= 0, (label, plan))
        return value

    regional = build_coordinator_ledger(doc, build_typed_boundary_ledger(doc))["regional"]
    replay = replay_repartition_tasks(graph)
    check(len(paths) == len(regional) == len(old_paths), label)
    check({p["region"] for p in paths} == set(old_paths), label)
    workers = defaultdict(dict)
    for node in graph["nodes"]:
        if node["kind"] == "worker_execution":
            attr = node["attributes"]
            workers[attr["region"]][node["id"]] = attr
    observed = set()
    branches, tasks = [], []
    for p in sorted(paths, key=lambda item: item["region"]):
        key = p["regional_statement_id"]
        region, owner = p["region"], nodes[key]
        before = old_paths[region]
        where = label, region
        check(p["path_attribution_status"] == "proven" and p["p_core_8d_status"] == "observed", where)
        check(p["workers_expected"] == p["workers_observed"] == 2, where)
        check(p["S_fetch"] == int(exec_row["fetch_size"]), where)
        check(p["local_coord_tasks"] == 1 and p["branches_in_same_region"] == 1, where)
        check(owner["region"] == region and owner["global_pid"], where)
        check(all(w["global_pid"] == owner["global_pid"] for w in workers[region].values()), where)
        written = [root(w, "actual_worker_plan") for w in workers[region]]
        check(sum(written) * 8192 == p["T_w_bytes"], where)

        # Svaki podplan ima vlastiti korijen. Deklaracija u vanjskom planu
        # ne predstavlja još jedno izvršenje istog zadatka.
        outer = root(key, "regional_plan")
        prep = root(key, "citus_internal_stage_plan")
        check((outer + prep) * 8192 == p["T_c_bytes"], where)
        declaration, = edges[key, "coordinator_local_execution"]
        fingerprint = nodes[declaration]["source_text_sha256"]
        local = edges[key, "coordinator_task_execution"]
        target, = (job for job in local if fingerprint == (
            nodes[job].get("correlation_text_sha256") or nodes[job]["source_text_sha256"]))
        check(bool(p["repartition_present"]) == (key in replay), where)
        partition_count = 0
        if key in replay:
            links = replay[key]
            check(not links["issues"] and not links["unresolved"], where)
            check(links["other_local"] == [target], where)
            check(len(links["map_candidates"]) == links["expected_maps"], where)
            partition_count = links["expected"]
            check(len(links["resolved"]) == partition_count, where)
            merges = set(links["resolved"])
            check(merges - set(workers[region]) == set(local) - {target}, where)
            check(merges | set(links["map_candidates"]) == set(workers[region]) | (set(local) - {target}),
                  where)
        else:
            check(local == [target], where)

        total = 0
        for job in sorted(local):
            item = nodes[job]
            check(item["region"] == region and item["global_pid"] == owner["global_pid"], where)
            check(item["global_pid_consistent"] and
                  int(item["coordinator_pid"]) != int(owner["coordinator_pid"]), where)
            identity = (item["coordinator_host"], item["backend_lineage_id"],
                        item["backend_statement_sequence"])
            check(identity not in observed and item["parent_backend_statement_sequence"] is None,
                  where)
            observed.add(identity)
            settings(item, budget(exec_row, region))
            blocks = root(job, "coordinator_task_plan")
            total += blocks
            partition = ""
            if job != target:
                partition = item["citus_repartition_merge_identity"]["destination_partition_id"]
            tasks.append(dict(oznaka=label, region=region, plan=job,
                              pid=item["coordinator_pid"], naredba=item["backend_statement_sequence"],
                              global_pid=item["global_pid"], particija=partition, blokovi=blocks))

        account = regional[key]["coordinator_plan_root_resources"]
        spill = account["temp_written_blocks"]
        check(spill["coverage_status"] == "complete", where)
        check(account["uncaptured_local_task_plan_count"] == 0, where)
        check(outer + prep + total == spill["value"], where)
        fields = ("W", "W_spread_abs", "W_isf_denom_abs", "R_g", "C", "R_f", "K_fetch", "S_fetch",
                  "T_w_bytes", "T_w_max_worker_bytes", "D_rep_bytes", "regional_agg_present",
                  "repartition_present", "worker_spill_present", "regional_spill_present")
        branches.append(dict(oznaka=label, region=region, izvorna_grana=before["path_id"],
                             grana=p["path_id"], pid=owner["coordinator_pid"],
                             global_pid=owner["global_pid"], work_mem_kib=budget(exec_row, region),
                             particije=partition_count, planovi_radnih=len(written),
                             vanjski=outer, priprema=prep, zavrsni=root(target, "coordinator_task_plan"),
                             spajanja=total - root(target, "coordinator_task_plan"),
                             ukupno=int(spill["value"]), **{k: p[k] for k in fields}))
    check(len(tasks) == sum(n["kind"] == "coordinator_task_execution" for n in graph["nodes"]), label)
    return branches, tasks


def read_trace(trace_dir, run, old, before, query):
    src = trace_dir / (run["oznaka"] + ".json.gz")
    with src.open("rb") as stream:
        check(hashlib.file_digest(stream, "sha256").hexdigest() == run["novi_gz_sha256"], src)
    # Isti postupak za osnovne mjere kao u razvojnoj arhivi. Zasebne
    # procese koordinatora poslije toga dodaje sadašnji fizički obračun.
    result = extract_one_trace(dict(
        old, source_path=str(src), source_kind="gzip", declared_topology=old["topology_id"],
        declared_scale=old["data_scale"], declared_wan_ms=0, declared_fetch_size=None))
    check("error" not in result and result["exec"]["attribution_complete"], src)
    check(len(result["paths"]) == int(run["grane"]), src)
    # Inventar prethodno otvara isti snimak. U memoriji je po jedan graf.
    with gzip.open(src, "rb") as stream:
        doc = json.load(stream)
    check_trace(doc, old, run, query)
    return extract(doc, old, result["paths"], before, run["oznaka"])


def sources():
    old = {r["trace_sha256"]: r for r in read_csv_rows(INV / "execution_inventory.csv")}
    affected = {(r["trace_sha256"], r["path_id"])
                for r in read_csv_rows(HERE.parent / "planovi.csv")}
    branches = defaultdict(dict)
    for row in read_csv_rows(INV / "path_inventory.csv"):
        sha = row["trace_sha256"]
        if (sha, row["path_id"]) in affected:
            check(row["region"] not in branches[sha], sha)
            branches[sha][row["region"]] = row
    check(len(branches) == 102 and len(affected) == sum(map(len, branches.values())) == 184, INV)
    return old, branches


def aggregate(runs, branches, old, before):
    """Jedan red po stanju i regionu, nakon objedinjavanja ponavljanja."""
    labels = {r["oznaka"]: r for r in runs}
    groups = defaultdict(list)
    for b in branches:
        r = labels[b["oznaka"]]
        sha = r["izvor_sha256"]
        execution = old[sha]
        original = before[sha][b["region"]]
        key = (execution["campaign_id"], execution["state_id"], b["region"])
        value = int(original["T_c_bytes"])
        check(value % 8192 == 0, key)
        groups[key].append((r, execution, value // 8192, b))
    for (campaign, state, region), group in sorted(groups.items()):
        runs_in_group, executions, initial, rows = zip(*group)
        profile, = {r["profil"] for r in runs_in_group}
        family, = {e["semantic_sql_family"] for e in executions}
        exchange, = {b["repartition_present"] for b in rows}
        partial = median(int(b["vanjski"]) + int(b["priprema"]) for b in rows)
        full = median(int(b["ukupno"]) for b in rows)
        yield dict(kampanja=campaign, stanje=state, region=region, familija=family,
                   profil=profile, snimci=" ".join(sorted(b["oznaka"] for b in rows)),
                   razmjena=exchange, arhiva=median(initial), bez_zadataka=partial,
                   sa_zadacima=full, razlika=full - partial)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tragovi", type=Path, help="Lokalne datoteke t001.json.gz do t102.json.gz")
    parser.add_argument("izlaz", type=Path, help="Novi direktorij za grane, zadatke i putanje")
    args = parser.parse_args()
    old, before = sources()
    runs = read_csv_rows(HERE / "izvrsenja.csv")
    queries = json.loads((HERE / "upiti.json").read_text(encoding="utf8"))
    check(len(runs) == len(before) and {r["izvor_sha256"] for r in runs} == set(before), HERE)
    branches, tasks = [], []
    for run in runs:
        sha = run["izvor_sha256"]
        sub, details = read_trace(args.tragovi, run, old[sha], before[sha], queries[run["sql_sha256"]])
        branches.extend(sub)
        tasks.extend(details)
    args.izlaz.mkdir(parents=True, exist_ok=False)
    paths = list(aggregate(runs, branches, old, before))
    check(len(paths) == 86, "broj objedinjenih putanja")
    for table, records in (("grane", branches), ("zadaci", tasks), ("putanje", paths)):
        path = args.izlaz / (table + ".csv")
        write_csv(path, list(records[0]), records)
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
        print(f"{table}: {len(records)}")


if __name__ == "__main__":
    main()
