#!/usr/bin/env python3
"""Obnovi pojedinačna očitanja iz glavnih snimaka L1 i L2. CSV ide na standardni izlaz."""
import argparse
import csv
import hashlib
import json
import sys
import tarfile
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "citracer/src"))
sys.path.insert(0, str(ROOT / "benchmarks/reprezentacije-v1/inventar"))
import build_inventory as inventory
from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.coordinator_accounting import build_coordinator_ledger

LIVE = ROOT / "dokazi/06-reprezentacije-v1/rezultati_live"


def capture(archive, item):
    path = (archive / item["relative_archive_path"]).resolve()
    assert path.is_relative_to(archive) and path.stat().st_size == int(item["bytes"])
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"], path
    raw, hooks = None, {}
    with tarfile.open(path, "r|gz", bufsize=1024 * 1024) as tar:
        for member in tar:
            name = member.name.removeprefix("./")
            if name == "trace/trace-document.json":
                assert raw is None and member.isfile()
                raw = tar.extractfile(member).read()
            if name.endswith("/postgres-hook-events.json") and "-coord-1/" in name:
                region = name.split("/")[2].removesuffix("-coord-1")
                assert region not in hooks and member.isfile()
                hooks[region] = json.load(tar.extractfile(member))["documents"]
    assert raw and set(hooks) == {"eu", "us", "apac"}, path
    return raw, hooks


def branches(raw, state, block, rep):
    # Prvobitni čitač operanada obrađuje isti dokument kao i novi obračun.
    sid = state["state_id"]
    qid = state["logical_question_id"]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "trace-document.json"
        path.write_bytes(raw)
        entry = dict(source_path=str(path), source_kind="json", campaign_id=state["panel"],
                     dataset_group=state["subpanel"], schema_name=state["schema_name"],
                     state_id=sid, repetition_id=str(rep), logical_question_id=qid,
                     sql_family=f"{state['schema_name']}:{state['panel']}:{qid}",
                     template_or_variant=sid, declared_scale=state["data_scale"],
                     declared_wan_ms=block["wan_ms"], declared_topology="r3w2")
        result = inventory.extract_one_trace(entry)
    assert "error" not in result and result["exec"]["trace_valid"], sid
    paths = result["paths"]
    assert len(paths) == 3 and {b["region"] for b in paths} == {"eu", "us", "apac"}
    return sorted(paths, key=lambda b: b["region"])


def key(pid, event):
    return int(pid), int(event["backend_statement_sequence"]), event["source_text_sha256"]


def extract(archive, item, block, state, rep):
    raw, hooks = capture(archive, item)
    paths = branches(raw, state, block, rep)
    doc = json.loads(raw)
    assert doc["validation"]["complete"] and not doc["validation"]["incomplete_layers"]
    result = doc["execution_state"]["result_evidence"]
    assert result["result_semantics"] == "ordered" and len(result["result_sha256"]) == 64
    settings = doc["context_snapshot"]["content"]["postgres_settings_by_scope"]["node_snapshots"]
    assert len(settings) == 10 and all(int(x["block_size"]["setting"]) == 8192 for x in settings.values())
    for role, setting, count in (("-coord-", "reg_wm", 3), ("-worker-", "wrk_wm", 6)):
        expected = {"64MB": 65536, "64kB": 64}[block[setting]]
        mem = [int(x["work_mem"]["setting"]) for host, x in settings.items() if role in host]
        assert mem == [expected] * count, (item["archive_id"], mem)
    graph = doc["operator_execution_graph"]
    nodes = {n["id"]: n["attributes"] for n in graph["nodes"]}
    edges = defaultdict(list)
    for e in graph["edges"]:
        edges[e["source"], e["relation"]].append(e["target"])
    ledger = build_coordinator_ledger(doc, build_typed_boundary_ledger(doc))["regional"]
    assert set(ledger) == {b["regional_statement_id"] for b in paths}
    for b in paths:
        root = b["regional_statement_id"]
        region = b["region"]
        owner = nodes[root]
        assert owner["region"] == region and b["path_attribution_status"] == "proven"
        assert b["p_core_8d_status"] == "observed" and b["workers_observed"] == 2
        workers = {n["id"] for n in graph["nodes"]
                   if n["kind"] == "worker_execution" and n["attributes"]["region"] == region}
        assert len(workers) == b["matched_worker_executions"]
        written = 0
        for w in workers:
            assert nodes[w]["global_pid"] == owner["global_pid"]
            plan, = edges[w, "actual_worker_plan"]
            written += nodes[plan]["properties"]["Temp Written Blocks"]
        assert written * 8192 == b["T_w_bytes"]
        if b["repartition_present"]:
            # Pri višefaznom spajanju provjerava se pripadnost oba koraka
            # istoj grani i svaka datoteka, uključujući lokalno preuzete.
            links = [x["target"] for x in graph["edges"]
                     if x["relation"] == "repartition_stage_worker_execution" and x["target"] in workers]
            assert set(links) == workers and len(links) == len(workers)
            parts = defaultdict(list)
            for node in doc["intermediate_result_graph"]["nodes"]:
                if node["attributes"].get("region") == region:
                    parts[node["kind"]].append(node["attributes"])
            produced = Counter(p["result_id"] for p in parts["produced_fragment"])
            batches = parts["transfer_batch"]
            assert produced and set(produced.values()) == {1}
            assert all(len(z["result_ids"]) == 1 for z in batches)
            assert produced == Counter(z["result_ids"][0] for z in batches)
            assert sum(z["transfer_bytes"]["value"] for z in batches) == b["D_rep_bytes"]
        else:
            assert b["task_closure_ok"] and b["D_rep_bytes"] == 0
        account = ledger[root]["coordinator_plan_root_resources"]
        total = account["temp_written_blocks"]
        assert total["coverage_status"] == "complete" and not account["uncaptured_local_task_plan_count"]
        pid = int(owner["coordinator_pid"])
        # Pripremu u istom procesu broji njen korijen. Za zasebne zadatke
        # provjeri PID i svako pojedinačno očitanje prema izvornom događaju.
        outer, = edges[root, "regional_plan"]
        outer_blocks = nodes[outer]["properties"]["Temp Written Blocks"]
        stages = edges[root, "citus_internal_stage_plan"]
        stage_blocks = [nodes[x]["properties"]["Temp Written Blocks"] for x in stages]
        jobs = {}
        for task in edges[root, "coordinator_task_execution"]:
            plan, = edges[task, "coordinator_task_plan"]
            other = nodes[task]
            ident = key(other["coordinator_pid"], other)
            assert ident[0] != pid and ident not in jobs
            jobs[ident] = nodes[plan]["properties"]["Temp Written Blocks"]
        events = [e for e in hooks[region] if e["capture_role"] == "task_plan"
                  and str(e["global_pid"]) == str(owner["global_pid"])]
        secondary = [e for e in events if int(e["pid"]) != pid]
        assert len(secondary) == len(jobs)
        assert {key(e["pid"], e): e["plan"]["Plan"]["Temp Written Blocks"] for e in secondary} == jobs
        assert Counter(e["plan"]["Plan"]["Temp Written Blocks"] for e in events
                       if int(e["pid"]) == pid) == Counter(stage_blocks)
        assert outer_blocks + sum(stage_blocks) + sum(jobs.values()) == total["value"]
        assert (outer_blocks + sum(stage_blocks)) * 8192 == b["T_c_bytes"]
        yield dict(oznaka=item["archive_id"], region=region, rezultat=result["result_sha256"],
                   tipovi=result["column_type_signature"], redovi=result["result_row_count"],
                   W=int(b["W"]), R_g=int(b["R_g"]), B=int(b["B"]), K_f=int(b["K_fetch"]),
                   D_rep=int(b["D_rep_bytes"]), T_w=int(b["T_w_bytes"]), agregacija=int(b["regional_agg_present"]),
                   vanjski=outer_blocks, priprema=sum(stage_blocks), planova=len(jobs), zadaci=sum(jobs.values()))


def main():
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arhiva", type=Path, help="Korijen sa poddirektorijem main/runs")
    archive = parser.parse_args().arhiva.resolve()
    plan = json.loads((LIVE / "campaign_plan.json").read_text(encoding="utf8"))
    states = {s["state_id"]: (b, s) for b in plan["blocks"] for s in b["states"] if s["panel"] in ("L1", "L2")}
    with (LIVE / "LIVE_TRACE_INDEX.csv").open(encoding="utf8", newline="") as f:
        items = {r["archive_id"]: r for r in csv.DictReader(f)
                 if r["phase"] == "main" and r["archive_id"].startswith(("L1", "L2"))}
    assert len(items) == 204 and set(items) == {f"{s}__r{i}" for s in states for i in (1, 2, 3)}
    writer = None
    for tag, item in sorted(items.items()):
        state, rep = tag.rsplit("__r", 1)
        for row in extract(archive, item, *states[state], rep):
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)


if __name__ == "__main__":
    main()
