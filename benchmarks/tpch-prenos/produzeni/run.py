"""Serial 600-second extension and network panel with the original per-step journal."""

import json
from concurrent.futures import ThreadPoolExecutor
import hashlib
import time

from scope import D, HERE, ORIGINAL, shared as c
from checkpoint import capture, stable
from collect import FINAL, archive, fetch, gate, j, probe, space
from heartbeat import heartbeat
from network import latest

SLOW = {3, 17, 21}
WITHHELD = {2, 16, 20}


def freeze():
    if (D / "LOCK.json").exists():
        lock = c.read(D / "LOCK.json")
        assert all(c.sha(c.ROOT / name) == h for name, h in lock["files"].items())
        return
    assert (D / "checkpoint/meter-control.json").is_file()
    base = c.read(ORIGINAL / "schedule.json")
    files = [
        HERE / "PROTOKOL.md",
        HERE / "meter.py",
        HERE / "network.py",
        ORIGINAL / "LOCK.json",
        ORIGINAL / "modeli.json",
        D / "population.json",
        c.ROOT / "dokazi/09-tpch-prenos/SHA256SUMS",
    ]
    steps = []
    for rep, first in [(1, [3, 6, 17, 4, 21]), (2, [21, 14, 17, 12, 3])]:
        pool = {
            r["q"]: r
            for r in base
            if r["phase"] == "main" and r["rep"] == rep and r["q"] not in WITHHELD
        }
        for q in first + [q for q in pool if q not in first]:
            orig = pool[q]
            query = ORIGINAL / orig["sql"]
            oracle = ORIGINAL / "oracle/main" / f"q{q:02}.json"
            reference = c.read(oracle)
            assert (
                c.sha(query) == orig["sha256"]
                and reference["sql_sha256"] == orig["oracle_sha256"]
            )
            files.extend([query, oracle])
            original_outcome = c.read(ORIGINAL / "runs" / orig["id"] / "outcome.json")
            assert original_outcome["sql_status"] == (
                "timed_out" if q in SLOW else "complete"
            )
            steps.append(
                dict(
                    id=f"net-r{rep}-q{q:02}",
                    phase="produzeni",
                    q=q,
                    rep=rep,
                    original=orig["id"],
                    sql=str(query.relative_to(c.ROOT)),
                    sha256=orig["sha256"],
                    expected=str(oracle.relative_to(c.ROOT)),
                    timeout=600 if q in SLOW else 120,
                )
            )
    assert len(steps) == 38
    c.write(D / "schedule.json", steps)
    files.append(D / "schedule.json")
    c.write(
        D / "LOCK.json",
        dict(
            time=time.time(),
            files={str(p.relative_to(c.ROOT)): c.sha(p) for p in files},
        ),
    )


def ready():
    rows = latest()
    now = time.time()
    assert all(abs(now - v[2] * 1e-9) < 3.5 for v in rows.values()), "Stalled sampler"
    if space() < 2600:
        raise RuntimeError("Low controller disk space")


def gac_time():
    return float(c.remote(c.GAC, "date +%s.%N"))


def quiet(folder, timed_out_run=None):
    if timed_out_run:
        tag = (
            "citracer-trace:" + hashlib.sha256(timed_out_run.encode()).hexdigest()[:32]
        )
        cancelled = c.sql(
            c.GAC,
            f"SELECT pg_cancel_backend(pid) FROM pg_stat_activity WHERE application_name='{tag}' AND state='active' AND backend_type='client backend' AND pid<>pg_backend_pid()",
        )
        c.write(
            folder / "after-timeout.json",
            {"run": timed_out_run, "cancelled_still_active": cancelled.splitlines()},
        )

    def count(node):
        return int(
            c.sql(
                node,
                "SELECT count(*) FROM pg_stat_activity WHERE pid<>pg_backend_pid() AND backend_type='client backend' AND state='active'",
            )
        )

    nodes = sorted(c.config()[2])
    with ThreadPoolExecutor(max_workers=10) as pool:
        for _ in range(30):
            values = dict(zip(nodes, pool.map(count, nodes)))
            if not any(values.values()):
                return
            time.sleep(2)
    c.write(folder / "non-idle.json", values)
    raise RuntimeError("Wait for active database clients before the next capture")


def one(api, s, contract, beat):
    folder = D / "runs" / s["id"]
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "outcome.json").exists():
        o = c.read(folder / "outcome.json")
        if o.get("run_id"):
            d = folder / o["label"]
            assert c.sha(d / "capture.tar.gz") == o["archive_sha256"]
            if o.get("trace_sha256"):
                assert c.sha(d / "trace.json") == o["trace_sha256"]
        return o
    if not (folder / "plan.json").is_file():
        c.write(folder / "baseline.json", contract)
        c.write(
            folder / "plan.json",
            dict(
                baseline_sha256=c.sha(folder / "baseline.json"),
                steps=[s],
                lock=c.sha(D / "LOCK.json"),
                controller=c.GAC,
            ),
        )
    if not (folder / "journal.sqlite3").exists():
        j(folder, "init")
    last = json.loads(j(folder, "status")).get("last_attempt")
    if (
        last
        and last["state"] == "closed"
        and (folder / last["label"] / "rejected-before-sql.json").is_file()
    ):
        last = None
    if not last and any(
        c.read(p)["question"] == s["q"]
        for p in (D / "incidents").glob("*/decision.json")
    ):
        outcome = dict(
            step=s["id"],
            q=s["q"],
            rep=s["rep"],
            phase=s["phase"],
            status="not_submitted",
            accepted=False,
            run_id=None,
            sql_status=None,
        )
        c.write(folder / "outcome.json", outcome)
        return outcome
    sql = c.ROOT / s["sql"]
    assert c.sha(sql) == s["sha256"]
    if not last:
        gate(folder)
        quiet(folder)
        ready()
        start = gac_time()
        time.sleep(8)
        end = gac_time()
        c.write(folder / "idle.json", dict(start=start, end=end))
        label = j(folder, "intent", s["id"])
    else:
        label = last["label"]
    p = folder / label
    p.mkdir(exist_ok=True)
    req = dict(
        target_id="gac",
        label=label,
        sql=sql.read_text(),
        dataset_snapshot_id="tpch-sf1-" + c.sha(D / "population.json")[:20],
        logical_question_id=f"TPCH-Q{s['q']:02}",
        query_variant_id="network-extension",
        timeout_seconds=s["timeout"],
        result_semantics="unordered_multiset",
        session_settings=c.SETTINGS,
    )
    if not (p / "request.json").exists():
        c.write(p / "request.json", req)
    assert c.read(p / "request.json") == req
    if last:
        rid = last.get("run_id")
        if not rid:
            hits = [
                r["run_id"]
                for r in fetch(api, "/v1/runs?limit=500")["runs"]
                if r.get("label") == label
            ]
            if len(hits) != 1:
                raise RuntimeError(
                    "Unresolved POST intent; reconcile exact label before retry"
                )
            rid = hits[0]
        current = fetch(api, "/v1/runs/" + rid)
    else:
        current = api("/v1/runs", req)
        rid = current["run_id"]
    while True:
        c.write(p / "latest.json", current)
        if not last or last["state"] not in ("verified", "closed"):
            j(folder, "observe", label, p / "latest.json")
        beat(
            operation=current["phase"],
            step=s["id"],
            label=label,
            run_id=rid,
            last_controller_contact=time.time(),
        )
        if current["status"] in FINAL:
            break
        current = fetch(
            api,
            f"/v1/runs/{rid}/wait?after_revision={current.get('revision', 0)}&timeout_seconds=15",
        )
    received = fetch(api, "/v1/runs/" + rid + "/artifacts/request.json")
    assert all(
        req[k] == received[k]
        for k in (
            "label",
            "target_id",
            "session_settings",
            "timeout_seconds",
            "result_semantics",
            "dataset_snapshot_id",
        )
    )
    assert all(
        req[k] == received["query_identity"][k]
        for k in ("logical_question_id", "query_variant_id")
    )
    assert req["sql"].strip().rstrip(";") == received["sql"].strip().rstrip(";")
    beat(operation="archive", step=s["id"], run_id=rid)
    state, diag = archive(p, rid)
    ex = state.get("execution") or {}
    reference = c.read(c.ROOT / s["expected"])
    semantic = all(
        ex.get(k) == reference[k]
        for k in (
            "result_sha256",
            "result_row_count",
            "result_semantics",
            "canonicalization_version",
        )
    )
    ok = bool(
        state["status"] == "complete"
        and semantic
        and diag.get("valid")
        and diag.get("complete")
        and diag.get("capture_quality") == "complete"
    )
    o = dict(
        step=s["id"],
        phase=s["phase"],
        q=s["q"],
        rep=s["rep"],
        timeout=s["timeout"],
        label=label,
        run_id=rid,
        status=state["status"],
        error=state.get("error"),
        sql_status=ex.get("status"),
        duration_ms=ex.get("duration_ms"),
        start=ex.get("started_at_unix"),
        end=ex.get("finished_at_unix"),
        result_semantic_ok=semantic,
        reference_sha256=reference["result_sha256"],
        result_sha256=ex.get("result_sha256"),
        returned_rows=ex.get("result_row_count"),
        accepted=ok,
        **diag,
    )
    c.write(p / "quality.json", o)
    if ok and (not last or last["state"] != "verified"):
        c.write(
            p / "receipt.json",
            dict(
                accepted=True,
                run_id=rid,
                trace_file="trace.json",
                trace_sha256=diag["trace_sha256"],
            ),
        )
        j(folder, "verify", label, p / "receipt.json")
    elif (
        state["status"] == "complete"
        and not ok
        and (not last or last["state"] != "closed")
    ):
        j(folder, "close", label, "Quality or SQL mismatch")
    if "server closed the connection unexpectedly" in diag.get("stderr_tail", ""):
        from incident import record

        if not record(o):
            raise RuntimeError("Unexpected connection loss; inspect before continuing")
    quiet(folder, rid if ex.get("status") == "timed_out" else None)
    gate(folder)
    c.write(folder / "outcome.json", o)
    if ex.get("status") == "complete" and not semantic:
        raise RuntimeError("Query result mismatch")
    return o


def run():
    c.assert_lock()
    freeze()
    cfg = D / "measurement-baseline.json"
    actual = probe()
    if not cfg.exists():
        c.write(cfg, {"scopes": {"dataset": {"expected": actual}}})
    assert c.read(cfg)["scopes"]["dataset"]["expected"] == actual
    snapshot = capture()
    assert stable(snapshot, False) == stable(c.read(D / "initial.json"), False)
    c.write(D / f"measurement-start-{time.time_ns()}.json", snapshot)
    key, token, h = c.config()
    result = []
    with c.controller(key, h[c.GAC], token) as api, heartbeat(D) as beat:
        live = [
            r
            for r in fetch(api, "/v1/runs?limit=500")["runs"]
            if r["status"] not in FINAL
        ]
        known = {p.parent.name for p in (D / "runs").glob("*/*/request.json")}
        if any(r.get("label") not in known for r in live):
            raise RuntimeError("Other active capture")
        for s in c.read(D / "schedule.json"):
            o = one(api, s, c.read(cfg), beat)
            result.append(o)
            c.write(D / "measurement-progress.json", result)
            print(
                f"{len(result)}/38",
                s["id"],
                o["sql_status"],
                o.get("duration_ms"),
                o["accepted"],
                flush=True,
            )
        end = capture()
        c.write(D / "measurement-end.json", end)
        assert stable(snapshot) == stable(end)
    c.mark("main", dict(steps=len(result), accepted=sum(r["accepted"] for r in result)))


if __name__ == "__main__":
    run()
