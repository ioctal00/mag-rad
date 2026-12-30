#!/usr/bin/env python3
"""Ponovi obračun za razvojne grane s lokalnim zadatkom koordinatora."""
import argparse
import csv
import gzip
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "citracer/src"))
from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.coordinator_accounting import build_coordinator_ledger


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def process_evidence(doc, owner, task):
    """Identifikator sesije je zajednički. Porede se PID-ovi na istom serveru."""
    node = owner["region"] + "-coord-1"
    versions = doc["context_snapshot"]["content"]["software_versions"][node]
    citus = next(e["version"] for e in versions["extensions"] if e["name"] == "citus")
    if citus != "14.0-1" or not task["worker"].startswith("host=localhost "):
        raise ValueError("Provjera je ograničena na Citus 14 i vezu prema istom serveru")
    received = task["tuple_data_received"]
    if not float(received.split()[0]) > 0:
        raise ValueError("Nema potvrde prijema redova preko veze")
    events = doc["capture_context"].get("executor_lifecycle", {}).get(node)
    if events is None:
        return received, "nema_zapisa"
    matches = [e for e in events if e["status"] == "started"
               and str(e["global_pid"]) == str(owner["global_pid"])
               and e["source_text_sha256"] == task["source_text_sha256"]]
    if len(matches) != 1 or int(matches[0]["pid"]) == int(owner["coordinator_pid"]):
        raise ValueError("Nije potvrđen zaseban proces zadatka")
    return received, "razlicit"


def branches(doc, sha, rows):
    graph = doc["operator_execution_graph"]
    nodes = {n["id"]: n["attributes"] for n in graph["nodes"]}
    edges = defaultdict(list)
    for edge in graph["edges"]:
        edges[edge["source"], edge["relation"]].append(edge["target"])
    ledger = build_coordinator_ledger(doc, build_typed_boundary_ledger(doc))["regional"]
    for row in rows:
        region = row["regional_statement_id"]
        tasks = edges[region, "coordinator_local_execution"]
        roots = [plan for job in edges[region, "coordinator_task_execution"]
                 for plan in edges[job, "coordinator_task_plan"]]
        # Na svakoj od ovih grana poznat je jedan zadatak vanjskog Citus plana.
        outer, = edges[region, "regional_plan"]
        prep, = edges[region, "citus_internal_stage_plan"]
        local = [t for t in edges[outer, "citus_task"]
                 if nodes[t]["execution_site"] == "regional_coordinator"]
        if len(tasks) != int(row["local_coord_tasks"]) or tasks != local:
            raise ValueError(f"Različiti zadaci u {sha}")
        task, = tasks
        received, pid = process_evidence(doc, nodes[region], nodes[task])
        a = nodes[outer]["properties"]["Temp Written Blocks"]
        b = nodes[prep]["properties"]["Temp Written Blocks"]
        account = ledger[region]["coordinator_plan_root_resources"]
        total = account["temp_written_blocks"]
        if (roots or total["coverage_status"] != "partial"
                or account["uncaptured_local_task_plan_count"] != 1
                or a + b != total["value"] or (a + b) * 8192 != float(row["T_c_bytes"])):
            raise ValueError(f"Obračun se ne slaže s inventarom u {sha}, {region}")
        yield dict(trace_sha256=sha, path_id=row["path_id"], zadaci=len(tasks),
                   zasebni_planovi=len(roots), primljeno_od_zadatka=received, pid_zadatka=pid,
                   vanjski_blokovi=a, priprema_blokovi=b, blokovi=int(total["value"]),
                   obuhvat=total["coverage_status"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arhiva", type=Path, help="Korijen kojem su relativne putanje source_relpath")
    parser.add_argument("izlaz", type=Path, help="Nov CSV, postojeći se ne prepisuje")
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args()
    inv = args.repo / "benchmarks/reprezentacije-v1/inventar"
    sources = {r["trace_sha256"]: r["source_relpath"]
               for r in read_csv(inv / "execution_inventory.csv")}
    needs = defaultdict(list)
    for row in read_csv(inv / "path_inventory.csv"):
        if row["campaign_id"] not in {"corpus", "h1_physical", "formula"}:
            continue
        if int(row["local_coord_tasks"] or 0):
            needs[row["trace_sha256"]].append(row)
    out = []
    for sha, rows in sorted(needs.items()):
        source = (args.arhiva / sources[sha]).resolve()
        if not source.is_relative_to(args.arhiva.resolve()):
            raise ValueError("Izvor je izvan zadane arhive")
        raw = source.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError(f"Različit SHA-256 za {sha}")
        out.extend(branches(json.loads(raw), sha, rows))
    with args.izlaz.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(out[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(out)
    distinct = sum(r["pid_zadatka"] == "razlicit" for r in out)
    print(f"U {len(needs)} traga potvrđen je prijem od zadatka na {len(out)} grane. "
          f"Različit PID zabilježen je na {distinct} grana. "
          "Svi djelimični zbirovi odgovaraju inventaru.")


if __name__ == "__main__":
    main()
