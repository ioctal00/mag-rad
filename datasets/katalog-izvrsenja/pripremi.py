"""Build the local execution catalogue from archived evidence. Uses no servers."""
import argparse
import ast
import csv
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from functools import lru_cache

from rasporedi import entries

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LOCAL = ROOT / "local"
INV = LOCAL / "h1-svi-korpusi-20261204"
REC = LOCAL / "h1-oporavak-tragova-20261204"
CAM = LOCAL / "h1-izvrsenja-500-v1"
DESIGN = LOCAL / "h1-prijedlog-za-pregled-v3"
OUT = LOCAL / "katalog-izvrsenja"
HIST = ROOT / "dokazi/06-reprezentacije-v1/inventar/execution_inventory.csv"


def relative(path):
    return os.path.relpath(path, ROOT)


def rows(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def by_key(records, key):
    result = {r[key]: r for r in records}
    if len(result) != len(records):
        raise ValueError(f"Duplicate key {key}")
    return result


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def text_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def read_json(path):
    with (gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")) as f:
        return json.load(f)


def read_tar(path, run_id):
    """One sequential pass; SQL and the canonical member have independent provenance."""
    req, sql, source, trace = {}, None, None, None
    with tarfile.open(path, mode="r|gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            name = member.name.removeprefix("./")
            if name == "request.json":
                req = json.load(archive.extractfile(member))
                if req.get("sql"):
                    sql, source = req["sql"], member.name
            elif name == "query.sql" and not sql:
                sql, source = archive.extractfile(member).read().decode(), member.name
            elif name == "run.json":
                token = json.load(archive.extractfile(member)).get("run_id")
                if token and token != run_id:
                    raise ValueError(f"{path}: {token} != {run_id}")
            elif name in ("trace/trace-document.json", "trace-document.json"):
                trace = member.name
    return req, sql, f"{relative(path)}!{source}" if source else None, trace


def request_for(paths, run_id):
    # Look only inside a run directory belonging to this exact archival representation.
    for path in paths:
        folder = path.parent.parent if path.parent.name == "trace" else path.parent
        if path.parent.parts[-2:] == ("artifacts", "views"):
            folder = path.parents[2]
        reqfile = folder / "request.json"
        sqlfile = folder / "query.sql"
        if not reqfile.is_file() and not sqlfile.is_file():
            continue
        state = folder / "run.json"
        if state.is_file() and read_json(state).get("run_id") not in (None, run_id):
            continue
        req = read_json(reqfile) if reqfile.is_file() else {}
        if req.get("sql"):
            return req, req["sql"], relative(reqfile)
        if sqlfile.is_file():
            return req, sqlfile.read_text(), relative(sqlfile)
    return {}, None, None


@lru_cache
def archived_sql(corpus):
    """Candidate SQL from the actual campaign code; the trace must confirm its normalized hash."""
    from citracer.core.sql import sql_hash
    files = {
        "cell-2vcpu": sorted((LOCAL / "cell-2vcpu-20261202").glob("run*.py")),
        "citracer-fdw-direktne-sonde": [LOCAL / "citracer-popravke-v2/run_live_probes.py"],
        "revizija-online-upareno": sorted((ROOT / "benchmarks/baseline/sql/queries").glob("*.sql")),
    }.get(corpus, [])
    candidates = {}
    for path in files:
        if path.suffix == ".sql":
            sql = path.read_text()
            candidates[sql_hash(sql)] = (sql, relative(path))
        else:
            # Read constants only. Historical scripts can operate live infrastructure if executed.
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    sql = node.value
                    if sql.lstrip().lower().startswith(("select", "with")):
                        candidates.setdefault(sql_hash(sql), (sql, f"{relative(path)}:{node.lineno}"))
    return candidates


def prepare(task):
    row, aliases, origin, historical, recovery, design, verify = task
    rid = row["run"]
    original = Path(row["path"])
    path = original
    assets = []
    rep_paths = [Path(a["path"]) for a in aliases]
    for a, p in zip(aliases, rep_paths, strict=True):
        if not p.is_file():
            raise FileNotFoundError(p)
        assets.append((rid, relative(p), a["source"], a["case"], "inventory",
                       row["sha256"] if p == original else None))
    if original not in rep_paths or len(rep_paths) != int(row["copies"]):
        raise ValueError(f"Inconsistent representations: {rid}")
    linked_captures = set()
    for p in rep_paths:
        if p.name in ("trace.json", "trace-document.json", "trace-document.json.gz"):
            folder = p.parents[1] if p.parent.name == "trace" else p.parent
            capture = folder / "capture.tar.gz"
            if capture.is_file():
                linked_captures.add(capture)
    checksum = row["sha256"]
    if recovery:
        raw = CAM / recovery["izvor"]
        if not raw.is_file():
            raise FileNotFoundError(raw)
        linked_captures.discard(raw)
        assets.append((rid, relative(raw), row["source"], row["case"], "original_capture", recovery["izvor_sha256"]))
    for capture in sorted(linked_captures.difference(rep_paths)):
        assets.append((rid, relative(capture), row["source"], row["case"], "sibling_capture", None))
    if recovery and recovery["trag_putanja"]:
        path = REC / recovery["trag_putanja"]
        checksum = recovery["trag_sha256"]
        for prefix, role in (("trag", "reconstructed_trace"), ("paket", "collector_bundle")):
            recovered = REC / recovery[prefix + "_putanja"]
            if not recovered.is_file() or (verify and digest(recovered) != recovery[prefix + "_sha256"]):
                raise ValueError(f"Missing or changed {recovered}")
            assets.append((rid, relative(recovered), row["source"], row["case"], role, recovery[prefix + "_sha256"]))
    if verify and digest(original) != row["sha256"]:
        raise ValueError(f"Changed source: {original}")

    req, sql, sql_source = request_for([original, *rep_paths], rid)
    if path.name.endswith(".tar.gz"):
        tar_req, tar_sql, tar_source, member = read_tar(path, rid)
        if tar_sql:
            req, sql, sql_source = tar_req, tar_sql, tar_source
        kind = "tar:trace" if member else "tar:raw"
    else:
        member = None
        kind = "trace.json.gz" if path.suffix == ".gz" else "trace.json"
    if not sql:
        # A sibling capture can survive even when only the compact trace is catalogued.
        for rep in rep_paths:
            archive = rep.parent / "capture.tar.gz"
            if archive != path and archive.is_file():
                req, sql, sql_source, _ = read_tar(archive, rid)
                if sql:
                    break

    trace_identity = {}
    if not sql and kind in ("trace.json", "trace.json.gz"):
        metadata = read_json(path)
        trace_identity = metadata.get("execution_state", {}).get("query_identity") or {}
        match = archived_sql(row["source"]).get(trace_identity.get("normalized_sql_hash"))
        if match:
            sql, ref = match
            sql_source = ref + "#normalized_sql_hash"
        del metadata
    if path != original:
        import extract  # Exact graph projection used by the historical inventory.
        doc = read_json(path)
        if doc["document_id"] != recovery["dokument"]:
            raise ValueError(f"Unexpected rebuilt document for {rid}")
        projection = extract.shrink(doc)
    else:
        projection = read_json(INV / "cache" / (row["cache"] + ".json.gz"))
    if projection.get("token") != rid:
        raise ValueError(f"Trace identity mismatch: {rid} / {projection.get('token')}")
    quality = recovery["obnovljeni_trag"] if recovery else row["quality"]
    if (quality == "raw-only") != (kind == "tar:raw"):
        raise ValueError(f"Trace format inconsistent with {quality}: {path}")
    roots, ops = [], set()
    for p in projection["plans"]:
        scope, region = p["site"], p.get("reg") or None
        roots.append((rid, scope, region, p.get("host") or None, p.get("rootid"),
                      p.get("ex"), p.get("cursor")))
        for _, op in p["n"]:
            ops.add((rid, scope, region, op.get("Node Type"), op.get("Schema"), op.get("Relation Name")))
    branches = [(rid, i, b.get("id"), b.get("reg"), b.get("cursor"), b.get("sql"), b.get("cov"))
                for i, b in enumerate(projection["fdw"], start=1)]
    topology = ",".join(f"{r}={len(workers)}" for r, workers in sorted(projection["topo"].items()))
    observed = "|".join(sorted({p["reg"] for p in projection["plans"] if p.get("reg")}))
    ident = req.get("query_identity") or trace_identity
    family = design.get("porodica") or row["family"] or historical.get("sql_family")
    question = req.get("logical_question_id") or ident.get("logical_question_id") or historical.get("logical_question_id")
    settings = req.get("session_settings")
    variant = req.get("query_variant_id") or ident.get("query_variant_id") or historical.get("template_or_variant")
    detail = recovery.get("razlog") or recovery.get("slojevi") or ", ".join(map(str, projection.get("issues", [])))
    run = (rid, row["source"], row["case"], row["phase"], family, question, variant,
           origin.get("state") or historical.get("state_id"), design.get("ponavljanje") or origin.get("repeat"),
           row["profile"], req.get("dataset_snapshot_id"), historical.get("schema_name"),
           historical.get("data_scale"), historical.get("wan_delay_ms"), historical.get("fetch_size"),
           historical.get("gac_work_mem_kb"), historical.get("regional_work_mem_kb"), historical.get("worker_work_mem_kb"),
           topology, observed, sql, text_hash(sql) if sql else None, sql_source, compact(settings) if settings is not None else None,
           row["quality"], quality, "offline_replay" if recovery else "inventory", detail, relative(path), member, kind, checksum)
    link = []
    if design:
        sqlfile = DESIGN / design["sql"]
        if not sql or digest(sqlfile) != design["sql_sha256"] or text_hash(sql) != design["sql_sha256"]:
            raise ValueError(f"SQL disagrees with campaign schedule: {rid}")
        link.append((rid, design.get("panel"), design.get("uloga"), design.get("grupa_poredjenja"),
                     design.get("pitanje"), relative(sqlfile), design.get("prateci_ulazi") or None,
                     recovery["sql_rezultat_sha256"], design["source"]))
    return {"runs": [tuple(None if v == "" else v for v in run)], "assets": assets,
            "plan_roots": roots, "operators": sorted(ops, key=lambda r: tuple(v or "" for v in r)),
            "fdw_branches": branches, "campaign_design": link}


def tasks(verify):
    original = by_key(rows(INV / "izvrsenja.csv"), "run")
    aliases = defaultdict(list)
    for a in rows(INV / "duplikati-i-izvori.csv"):
        aliases[a["run"]].append(a)
    if original.keys() != aliases.keys():
        raise ValueError("Alias inventory does not cover the same executions")
    meta = by_key(rows(INV / "izvori.csv"), "path")
    history = by_key(rows(HIST), "execution_id")
    replayed = by_key(rows(REC / "provjera.csv"), "run_id")
    warm = by_key(rows(REC / "zagrijavanja.csv"), "run_id")
    if set(warm) != {rid for rid, r in replayed.items() if r["vrsta"] == "zagrijavanje"}:
        raise ValueError("Warm-up reconstruction inventory mismatch")
    for rid, r in warm.items():
        for k in ("dokument", "sql_rezultat_sha256", "izvor_sha256", "obnovljeni_trag"):
            if r[k] != replayed[rid][k]:
                raise ValueError(f"Warm-up reconstruction changed {k}: {rid}")
    replayed.update(warm)
    if set(replayed) != {rid for rid, r in original.items() if r["source"] == "H1-500"}:
        raise ValueError("Campaign IDs do not match replay IDs")
    design = by_key([dict(r, source=relative(DESIGN / n)) for n in ("raspored.csv", "zagrijavanja.csv")
                     for r in rows(DESIGN / n)], "id")
    if set(design) != {r["id"] for r in replayed.values()}:
        raise ValueError("Campaign design does not match the recorded runs")
    for rid, r in original.items():
        group = aliases[rid]
        origin = next(a for a in group if a["source"] == r["source"] and a["case"] == r["case"])
        rec = replayed.get(rid, {})
        yield (r, group, meta[origin["path"]], history.get(r["case"], {}), rec,
               design[rec["id"]] if rec else {}, verify)


def insert(db, table, records):
    if records:
        marks = ",".join("?" for _ in records[0])
        db.executemany(f"INSERT INTO {table} VALUES ({marks})", records)


def export(db, query, out):
    cursor = db.execute(query)
    with out.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([c[0] for c in cursor.description])
        writer.writerows(cursor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--verify-files", action="store_true", help="Hash original preferred artifacts and recovered files")
    args = parser.parse_args()
    sys.path.insert(0, str(INV))
    sys.path.insert(0, str(ROOT / "citracer/src"))
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        stage = Path(tmp)
        db = sqlite3.connect(stage / "katalog.sqlite")
        db.executescript((HERE / "shema.sql").read_text())
        with ProcessPoolExecutor(args.jobs) as pool:
            for result in pool.map(prepare, tasks(args.verify_files), chunksize=4):
                for table, records in result.items():
                    insert(db, table, records)
        for name, profile in read_json(DESIGN / "profili.json").items():
            folder = CAM / "profiles" / name
            if not (folder / "open.json").is_file() or not (folder / "closed.json").is_file():
                raise FileNotFoundError(folder)
            insert(db, "profiles", [("H1-500", name, profile["opis"], compact(profile["postavke"]),
                                    relative(DESIGN / "profili.json"), relative(folder))])
        insert(db, "excluded_files", [(relative(r["path"]), r["source"], r["case"], r["reason"])
                                     for r in rows(INV / "bez-upotrebljivog-plana.csv")])
        insert(db, "planned_conditions", list(entries(db, ROOT)))
        collections = [(corpus, group) for group, corpora in read_json(HERE / "kolekcije.json").items()
                       for corpus in corpora]
        insert(db, "collections", collections)
        if {x[0] for x in collections} != {x[0] for x in db.execute("SELECT DISTINCT corpus FROM runs")}:
            raise ValueError("Missing or unknown corpus in kolekcije.json")
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Invalid database")
        export(db, "SELECT * FROM corpora ORDER BY runs DESC, corpus", stage / "korpusi.csv")
        export(db, """SELECT s.*,r.historical_quality,r.sql_sha256 FROM selection s JOIN runs r
                    USING(run_id) ORDER BY corpus,case_id,run_id""", stage / "izvrsenja.csv")
        print(db.execute("SELECT count(*),count(sql_text),count(DISTINCT corpus) FROM runs").fetchone(), flush=True)
        db.close()
        inputs = [INV / (name + ".csv") for name in ("izvrsenja", "izvori", "duplikati-i-izvori", "bez-upotrebljivog-plana")]
        inputs += [INV / "extract.py", REC / "ponovi.py", REC / "provjera.csv", REC / "zagrijavanja.csv", HIST,
                   DESIGN / "raspored.csv", DESIGN / "zagrijavanja.csv", DESIGN / "profili.json",
                   LOCAL / "h1-prenos-profili-v1/plan.json", LOCAL / "tpch-sf1-prenos/schedule.json",
                   ROOT / "dokazi/07-faza2-obuhvat/faza2_live/campaign_plan.json",
                   ROOT / "dokazi/06-reprezentacije-v1/rezultati_live/campaign_plan.json"]
        manifest = {"git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                    "command": sys.argv, "verified_preferred_source_hashes": args.verify_files,
                    "inputs_sha256": {relative(p): digest(p) for p in inputs},
                    "builder_sha256": {p.name: digest(p) for p in
                                      (HERE / "pripremi.py", HERE / "rasporedi.py", HERE / "shema.sql", HERE / "kolekcije.json")},
                    "outputs_sha256": {p.name: digest(p) for p in stage.iterdir()}}
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        for file in stage.iterdir():
            file.replace(OUT / file.name)


if __name__ == "__main__":
    main()
