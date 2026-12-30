"""Export verifiable measurement windows, socket evidence and network samples."""

import json
import importlib
import shutil
import sys
import tarfile

from scope import D, HERE, ORIGINAL, shared as c

DST = c.ROOT / "dokazi/10-tpch-mreza"
sys.path.insert(0, str(DST))
obracun = importlib.import_module("obracun")


def raw_observations(out):
    fields = dict(
        gac_socket_coverage=None,
        gac_socket_rx_bytes=None,
        gac_socket_acked_bytes=None,
        raw_fdw_branch_bytes=None,
        raw_fdw_branches=None,
        unattributed_socket_rx_bytes=None,
    )
    if not out.get("run_id"):
        return fields, []
    folder = D / "runs" / out["step"] / out["label"]
    counters = []
    with tarfile.open(folder / "capture.tar.gz", "r|gz") as ar:
        for m in ar:
            if "/capture/nodes/" not in m.name or not m.name.endswith(
                "/postgres-hook-events.json"
            ):
                continue
            node = m.name.split("/")[-3]
            capture = json.load(ar.extractfile(m))
            stop = (capture.get("activation") or {}).get("stop") or {}
            loss = capture.get("queue_status_delta") or {}
            counters.append(
                dict(
                    step=out["step"],
                    node=node,
                    stop_reason=stop.get("stop_reason"),
                    max_events=stop.get("max_events"),
                    admitted_events=stop.get("admitted_events"),
                    max_bytes=stop.get("max_bytes"),
                    admitted_bytes=stop.get("admitted_bytes"),
                    dropped_window_budget=loss.get("dropped_window_budget"),
                    loss_observed=loss.get("loss_observed"),
                )
            )
            if node != c.GAC:
                continue
            docs = [
                d
                for d in capture.get("documents", [])
                if d.get("trace_id") == out["run_id"] and d.get("network_observation")
            ]
            if not docs:
                continue
            level = min(d["nesting_level"] for d in docs)
            roots = [d for d in docs if d["nesting_level"] == level]
            if len(roots) != 1:
                continue
            net = roots[0]["network_observation"]
            fields["gac_socket_coverage"] = (net.get("coverage") or {}).get("status")
            if (
                net.get("availability") != "observed"
                or fields["gac_socket_coverage"] != "complete"
            ):
                continue
            fields["gac_socket_rx_bytes"] = net["total_bytes_received"]
            fields["gac_socket_acked_bytes"] = net["total_bytes_acked"]
            assert (
                sum(e["bytes_received"] for e in net["endpoints"])
                == net["total_bytes_received"]
            )
            branches = net["fdw_branches"]
            if branches and all(
                b.get("availability") == "observed"
                and (b.get("coverage") or {}).get("status") == "complete"
                for b in branches
            ):
                assert len({b["branch_id"] for b in branches}) == len(branches)
                fields["raw_fdw_branches"] = len(branches)
                fields["raw_fdw_branch_bytes"] = sum(
                    b["bytes_received"] for b in branches
                )
                assert (
                    fields["raw_fdw_branch_bytes"]
                    == net["reconciliation"]["branch_bytes_received"]
                )
                fields["unattributed_socket_rx_bytes"] = net["reconciliation"][
                    "unattributed_bytes_received"
                ]
    return fields, counters


def native(root, out, phase):
    ledger = dict(
        phase=phase,
        q=out["q"],
        rep=out["rep"],
        step=out["step"],
        run_id=out.get("run_id"),
        sql=out.get("sql_status"),
        trace_sha256=out.get("trace_sha256"),
        fdw_tcp_received_bytes=None,
        fdw_scope=None,
        fdw_records=None,
        citus_task_result_bytes=None,
        task_scope=None,
        task_records=None,
        worker_wire_from_trace=None,
        repartition_markers=None,
        fetch_batch_bytes=None,
        fetch_batch_coverage=None,
    )
    if not out.get("trace_sha256"):
        return ledger
    p = root / "runs" / out["step"] / out["label"] / "trace.json"
    assert c.sha(p) == out["trace_sha256"]
    doc = c.read(p)
    ledgers = doc["execution_account"]["ledgers"]
    rollups = ledgers["dataflow"]["typed_boundaries"]["rollups"]
    for name, value, scope, count in [
        ("region_to_gac", "fdw_tcp_received_bytes", "fdw_scope", "fdw_records"),
        ("worker_to_region", "citus_task_result_bytes", "task_scope", "task_records"),
    ]:
        dim = rollups.get(name, {}).get("dimensions", {}).get("bytes", {})
        ledger[value] = dim.get("value")
        ledger[scope] = dim.get("coverage_status")
        ledger[count] = dim.get("observed_record_count")
    ledger["repartition_markers"] = (
        ledgers["structure"]["values"].get("repartition_marker_count", {}).get("value")
    )
    transfer = doc["intermediate_result_graph"]["summary"]
    ledger["fetch_batch_bytes"] = transfer.get("repartition_transfer_bytes")
    ledger["fetch_batch_coverage"] = transfer.get(
        "repartition_transfer_bytes_availability"
    )
    return ledger


def audit_run(step, out):
    if not out.get("run_id"):
        return {}
    p = D / "runs" / step["id"] / out["label"]
    assert c.sha(p / "capture.tar.gz") == out["archive_sha256"]
    oracle = c.read(c.ROOT / step["expected"])
    with tarfile.open(p / "capture.tar.gz") as ar:

        def obj(n):
            return json.load(ar.extractfile("./" + n))

        seen = obj("request.json")
        state = obj("run.json")
        assert seen["sql"].strip().rstrip(";") == (
            c.ROOT / step["sql"]
        ).read_text().strip().rstrip(";")
        assert (
            seen["timeout_seconds"] == step["timeout"]
            and seen["target_id"] == "gac"
            and seen["session_settings"] == c.SETTINGS
        )
        assert seen["query_identity"]["logical_question_id"] == f"TPCH-Q{step['q']:02}"
        assert (
            seen["dataset_snapshot_id"]
            == "tpch-sf1-" + c.sha(D / "population.json")[:20]
        )
        assert (
            out["run_id"] == state["run_id"]
            and state["label"] == seen["label"] == out["label"]
        )
        e = state.get("execution") or {}
        assert e.get("started_at_unix") == out.get("start") and e.get(
            "finished_at_unix"
        ) == out.get("end")
        health = (
            obj("capture/node-health.json")
            if "./capture/node-health.json" in ar.getnames()
            else {}
        )
        diag = dict(nodes=len(health))
        if "./source/collector-bundle.json" in ar.getnames():
            b = obj("source/collector-bundle.json")
            qs = [
                v["queue_status_delta"]
                for vs in b.get("capture_diagnostics", {}).values()
                if isinstance(vs, list)
                for v in vs
                if v.get("queue_status_delta") is not None
            ]
            diag = dict(
                nodes=len(health),
                queues=len(qs),
                queue_loss=sum(bool(x.get("loss_observed")) for x in qs),
                capture_quality=b["instrumentation"]["capture_quality"]["status"],
            )
        if e.get("status") == "complete" and out["result_semantic_ok"]:
            assert all(
                e[k] == oracle[k]
                for k in (
                    "result_sha256",
                    "result_row_count",
                    "result_semantics",
                    "canonicalization_version",
                )
            )
        if out["accepted"]:
            assert out["result_semantic_ok"]
            assert (
                len(health) == 10
                and diag["queue_loss"] == 0
                and diag["capture_quality"] == "complete"
            )
        return diag


def export():
    assert all(
        (D / "checkpoint" / (s + ".json")).exists()
        for s in (
            "config-end",
            "meter-restored",
            "controller-restored",
            "population-after",
            "restored",
        )
    )
    assert c.read(D / "work-mem-probes.json") == c.read(
        ORIGINAL / "work-mem-probes.json"
    )
    assert (
        c.read(D / "population.json")
        == c.read(ORIGINAL / "population.json")
        == c.read(D / "population-after.json")
    )
    source = D / "network"
    (DST / "uzorci").mkdir(parents=True, exist_ok=True)
    for n, record in c.read(source / "restored.json").items():
        p = source / (n + ".jsonl.gz")
        assert c.sha(p) == record["samples_sha256"]
        shutil.copyfile(p, DST / "uzorci" / p.name)
    shutil.copyfile(source / "installed.json", DST / "brojaci.json")
    shutil.copyfile(source / "calibration.json", DST / "pozitivna-kontrola.json")
    shutil.copyfile(source / "bulk.json", DST / "kontrolni-prenos.json")
    shutil.copyfile(source / "regional-join.json", DST / "regionalno-spajanje.json")
    shutil.copyfile(source / "endpoints.json", DST / "rute.json")
    for name in ("interfaces", "interfaces-end"):
        if (source / (name + ".json")).exists():
            shutil.copyfile(source / (name + ".json"), DST / (name + ".json"))
    shutil.copyfile(HERE / "PROTOKOL.md", DST / "PROTOKOL.md")
    shutil.copyfile(D / "schedule.json", DST / "raspored.json")
    shutil.copyfile(D / "LOCK.json", DST / "LOCK.json")
    c.write(
        DST / "satovi.json",
        {k: c.read(source / f"clock-{k}.json") for k in ("start", "end")},
    )
    results = []
    metrics = []
    socket_rows = []
    hook_rows = []
    for s in c.read(D / "schedule.json"):
        p = D / "runs" / s["id"]
        o = c.read(p / "outcome.json")
        diag = audit_run(s, o)
        idle = c.read(p / "idle.json") if (p / "idle.json").exists() else {}
        oracle = c.read(c.ROOT / s["expected"])
        results.append(
            dict(
                step=s["id"],
                q=s["q"],
                rep=s["rep"],
                timeout=s["timeout"],
                sql_sha256=s["sha256"],
                original_step=s["original"],
                run_id=o.get("run_id"),
                label=o.get("label"),
                status=o["status"],
                sql_status=o.get("sql_status"),
                start=o.get("start"),
                end=o.get("end"),
                duration_ms=o.get("duration_ms"),
                idle_start=idle.get("start"),
                idle_end=idle.get("end"),
                sql_equivalent=o.get("result_semantic_ok", False),
                accepted=o["accepted"],
                reference_rows=oracle["result_row_count"],
                returned_rows=o.get("returned_rows"),
                reference_sha256=oracle["result_sha256"],
                result_sha256=o.get("result_sha256"),
                archive_bytes=o.get("archive_bytes"),
                archive_sha256=o.get("archive_sha256"),
                trace_sha256=o.get("trace_sha256"),
                queue_records=diag.get("queues"),
                queue_loss=diag.get("queue_loss"),
                node_health=diag.get("nodes"),
                capture_quality=diag.get("capture_quality"),
                error=o.get("error"),
            )
        )
        metrics.append(native(D, o, "600s-network"))
        sockets, hooks = raw_observations(o)
        socket_rows.append(dict(step=s["id"], run_id=o.get("run_id"), **sockets))
        hook_rows.extend(hooks)
    for s in c.read(ORIGINAL / "schedule.json"):
        if s["phase"] == "main":
            metrics.append(
                native(
                    ORIGINAL,
                    c.read(ORIGINAL / "runs" / s["id"] / "outcome.json"),
                    "120s-original",
                )
            )
    obracun.write_csv(DST / "izvrsenja.csv", results)
    obracun.write_csv(DST / "citracer-mjere.csv", metrics)
    obracun.write_csv(DST / "gac-tcp-info.csv", socket_rows)
    obracun.write_csv(DST / "prozori-instrumentacije.csv", hook_rows)
    actual = c.read(D / "checkpoint/restored.json")["unique_controller_runs"]
    assert actual == sum(bool(r["run_id"]) for r in results)
    checkpoints = {
        n: c.read(D / "checkpoint" / (n + ".json"))
        for n in (
            "initial",
            "config-start",
            "loaded",
            "meter",
            "meter-control",
            "controller-600",
            "main",
            "bulk-control",
            "regional-control",
            "meter-restored",
            "population-after",
            "controller-restored",
            "restored",
            "config-end",
        )
    }
    c.write(
        DST / "obnova.json",
        dict(
            checkpoints=checkpoints,
            rules=c.read(source / "restored.json"),
            controller={
                k: c.read(D / "controller-limit" / (k + ".json"))
                for k in ("original", "active", "restored")
            },
            work_mem=c.read(D / "work-mem-probes.json"),
            population_sha256=c.sha(D / "population.json"),
            original_evidence_sha256=c.sha(c.ROOT / "dokazi/09-tpch-prenos/SHA256SUMS"),
            rejected_intents=[
                c.read(p) for p in (D / "runs").glob("*/*/rejected-before-sql.json")
            ],
            scripts={p.name: c.sha(p) for p in sorted(HERE.glob("*.py"))},
        ),
    )
    obracun.compute(DST, DST)


def checksums():
    files = [
        p
        for p in sorted(DST.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.name != "SHA256SUMS"
    ]
    for p in files:
        p.chmod(0o644)
    (DST / "SHA256SUMS").write_text(
        "".join(f"{c.sha(p)}  {p.relative_to(DST)}\n" for p in files)
    )


if __name__ == "__main__":
    if "--checksums" not in sys.argv:
        export()
    checksums()
