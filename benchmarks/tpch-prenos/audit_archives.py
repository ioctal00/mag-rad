"""Check the sealed requests against each controller archive, including unsuccessful attempts."""

import csv
import json
import tarfile
from common import D, SETTINGS, read, sha


def audit():
    rows = []
    snapshot = "tpch-sf1-" + sha(D / "population.json")[:20]
    hosts = set(read(D / "initial.json"))
    for s in read(D / "schedule.json"):
        base = D / "runs" / s["id"]
        outcome = read(base / "outcome.json")
        if not outcome.get("run_id"):
            continue
        p = base / outcome["label"]
        request = read(p / "request.json")
        source = D / s["sql"]
        assert sha(source) == s["sha256"] and request["sql"] == source.read_text()
        with tarfile.open(p / "capture.tar.gz") as ar:
            assert sha(p / "capture.tar.gz") == outcome["archive_sha256"]

            def obj(key):
                return json.load(ar.extractfile("./" + key))

            raw = obj("request.json")
            state = obj("run.json")
            assert raw["sql"].rstrip(";") == request["sql"].strip().rstrip(";")
            assert (
                raw["query_identity"]["logical_question_id"] == f"TPCH-Q{s['q']:02}"
                and raw["query_identity"]["query_variant_id"] == s["phase"]
            )
            assert (
                state["run_id"] == outcome["run_id"]
                and state["status"] == outcome["status"]
                and state["label"] == raw["label"] == outcome["label"]
            )
            assert (
                raw["dataset_snapshot_id"] == snapshot
                and raw["session_settings"] == SETTINGS
                and raw["target_id"] == "gac"
            )
            assert (
                raw["result_semantics"] == "unordered_multiset"
                and raw["timeout_seconds"] == 120
            )
            assert "./execution/result.csv" not in ar.getnames()
            health = (
                obj("capture/node-health.json")
                if "./capture/node-health.json" in ar.getnames()
                else {}
            )
            nodes_ok = sum(
                v.get("status") == "ready" or v.get("status") == "ok"
                for v in health.values()
            )
            has_bundle = "./source/collector-bundle.json" in ar.getnames()
            if has_bundle:
                bundle = obj("source/collector-bundle.json")
                quality = bundle["instrumentation"]["capture_quality"]
                queues = [
                    entry["queue_status_delta"]
                    for entries in bundle.get("capture_diagnostics", {}).values()
                    if isinstance(entries, list)
                    for entry in entries
                    if "queue_status_delta" in entry
                ]
                losses = sum(bool(q.get("loss_observed")) for q in queues if q)
            else:
                quality = {}
                queues = []
                losses = None
            reported = {}
            if outcome.get("trace_sha256"):
                context = read(p / "trace.json")["context_snapshot"]["content"][
                    "postgres_settings_by_scope"
                ]
                for layer in ("gac", "regional", "workers"):
                    value = context.get("target_backends", {}).get(layer, [])
                    entries = value if isinstance(value, list) else [value]
                    reported[layer] = sorted(
                        {
                            str(
                                e.get("effective_settings", {})
                                .get("work_mem", {})
                                .get("value")
                            )
                            for e in entries
                            if isinstance(e, dict)
                        }
                    )
            if outcome["accepted"]:
                assert (
                    set(health) == hosts
                    and quality["status"] == "complete"
                    and not losses
                )
                assert not any(
                    quality.get(k)
                    for k in (
                        "hook_loss_nodes",
                        "hook_loss_unknown_nodes",
                        "undrained_hook_queue_nodes",
                        "capture_window_stop_failure_nodes",
                    )
                )
            rows.append(
                dict(
                    step=s["id"],
                    run_id=outcome["run_id"],
                    sql_sha256=s["sha256"],
                    archive_sha256=outcome["archive_sha256"],
                    db_snapshot=snapshot,
                    status=state["status"],
                    node_health_records=len(health),
                    ready_or_ok=nodes_ok,
                    queue_records=len(queues),
                    queue_losses=losses,
                    trace_work_mem=json.dumps(reported, sort_keys=True),
                    capture_quality=quality.get("status"),
                    started=state.get("started_at_unix"),
                    sql_start=(state.get("execution") or {}).get("started_at_unix"),
                    sql_end=(state.get("execution") or {}).get("finished_at_unix"),
                    finished=state.get("finished_at_unix"),
                )
            )
    path = D / "results/archive-audit.csv"
    with path.open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return rows


if __name__ == "__main__":
    print("Verified archive and SQL binding for", len(audit()), "requests")
