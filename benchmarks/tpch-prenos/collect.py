"""Resume the ordered schedule without resubmitting existing captures."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
import re
import tarfile
import json
import subprocess
import sys
import time
from common import (
    COORDS,
    D,
    FED,
    GAC,
    HERE,
    ORACLE,
    ROOT,
    SETTINGS,
    SYS,
    TAG,
    assert_lock,
    config,
    conn,
    controller,
    mark,
    read,
    remote,
    sha,
    sql,
    write,
)
from checkpoint import capture, stable
from heartbeat import heartbeat

FINAL = ("complete", "failed", "aborted")
DATASET = "tpch-sf1-" + sha(D / "population.json")[:20]


def j(folder, *args):
    return subprocess.check_output(
        [sys.executable, str(SYS / "journal.py"), str(folder), *map(str, args)],
        text=True,
    ).strip()


def check_lock():
    for name, digest in read(D / "LOCK.json")["files"].items():
        if sha(ROOT / name) != digest:
            raise RuntimeError("Frozen input changed: " + name)


def probe():
    def part(n):
        schemas = [FED, ORACLE] if n == GAC else [TAG]
        vals = []
        for schema in schemas:
            vals.append(
                json.loads(
                    sql(
                        n,
                        f"""SELECT json_build_object('owner',obj_description('{schema}'::regnamespace,'pg_namespace'),'relations', (SELECT json_object_agg(relname,oid ORDER BY relname) FROM pg_class WHERE relnamespace='{schema}'::regnamespace AND relkind IN ('r','p','f')), 'login',current_user,'db',current_database(),'work_mem',current_setting('work_mem'))""",
                    )
                )
            )
        return n, vals

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(part, (GAC, *COORDS)))


def gate(folder):
    nonce = j(folder, "invalidate")
    val = probe()
    baseline = read(folder / "baseline.json")
    path = folder / f"gate-{nonce}.json"
    write(
        path,
        dict(
            ok=val == baseline["scopes"]["dataset"]["expected"],
            nonce=nonce,
            contract_sha256=sha(folder / "baseline.json"),
            scopes={"dataset": {"observed": val, "ok": True}},
        ),
    )
    if j(folder, "gate", path) != "ok":
        raise RuntimeError("Live input drift")


def fetch(api, path):
    for attempt in range(5):
        try:
            return api(path)
        except (OSError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 + attempt)


def space():
    return int(
        remote(
            GAC, "df -Pm /var/lib/citracer-controller | tail -1 | awk '{print $4}'"
        ).decode()
    )


def archive(folder, rid):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", rid):
        raise ValueError("Unexpected run id")
    tar = folder / "capture.tar.gz"
    if not tar.exists():
        tmp = folder / "capture.partial"
        command = f"tar -C /var/lib/citracer-controller/runs/{rid} --exclude='./execution/result.csv' -czf - ."
        with tmp.open("wb") as f:
            subprocess.run([*conn(GAC), command], stdout=f, check=True, timeout=600)
        with tarfile.open(tmp) as ar:
            assert json.load(ar.extractfile("./run.json"))["run_id"] == rid
            for member in ar:
                if (
                    member.issym()
                    or member.islnk()
                    or PurePosixPath(member.name).is_absolute()
                    or ".." in PurePosixPath(member.name).parts
                ):
                    raise ValueError("Invalid archive member")
        tmp.replace(tar)
    with tarfile.open(tar) as ar:
        state = json.load(ar.extractfile("./run.json"))
        diag = {"archive_sha256": sha(tar), "archive_bytes": tar.stat().st_size}
        if "./trace/trace-document.json" in ar.getnames():
            trace = ar.extractfile("./trace/trace-document.json").read()
            (folder / "trace.tmp").write_bytes(trace)
            (folder / "trace.tmp").replace(folder / "trace.json")
            doc = json.loads(trace)
            val = doc.get("validation", {})
            diag.update(
                valid=val.get("valid"),
                complete=val.get("complete"),
                issue_count=val.get("issue_count"),
                trace_sha256=sha(folder / "trace.json"),
            )
            graph = doc.get("operator_execution_graph", {})
            nodes = graph.get("nodes", [])
            diag["regional_roots"] = sum(
                n.get("kind") == "regional_execution" for n in nodes
            )
        if "./source/collector-bundle.json" in ar.getnames():
            bundle = json.load(ar.extractfile("./source/collector-bundle.json"))
            diag["capture_quality"] = bundle["instrumentation"]["capture_quality"][
                "status"
            ]
        if "./execution/stderr.log" in ar.getnames():
            diag["stderr_tail"] = (
                ar.extractfile("./execution/stderr.log")
                .read()[-1500:]
                .decode(errors="replace")
            )
        return state, diag


def run_step(api, step, contract, markbeat):
    folder = D / "runs" / step["id"]
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "outcome.json").exists():
        outcome = read(folder / "outcome.json")
        original = folder / (outcome.get("label") or "not-submitted")
        if outcome["status"] == "not_submitted":
            assert (
                outcome["source_step"] == "saved-build-incident"
                or (
                    D / "incidents" / outcome["source_step"] / "decision.json"
                ).is_file()
            )
            return outcome
        assert sha(original / "capture.tar.gz") == outcome["archive_sha256"]
        if outcome.get("trace_sha256"):
            assert sha(original / "trace.json") == outcome["trace_sha256"]
        return outcome
    decisions = [read(path) for path in (D / "incidents").glob("*/decision.json")]
    if not any(d["question"] == step["q"] for d in decisions):
        for old in read(HERE / "stop-conditions.json"):
            if (
                old["question"] == step["q"]
                and old["gac_extension_sha256"]
                == read(D / "initial.json")[GAC]["extension_sha"]
            ):
                decisions.append(
                    {
                        "question": step["q"],
                        "source_step": "saved-build-incident",
                        "reason": old["reason"],
                    }
                )
    decision = next(
        (
            d
            for d in decisions
            if d["question"] == step["q"] and d["source_step"] != step["id"]
        ),
        None,
    )
    if decision:
        if (folder / "journal.sqlite3").exists():
            raise RuntimeError("Resolve prior intent before withholding an item")
        outcome = dict(
            step=step["id"],
            phase=step["phase"],
            q=step["q"],
            rep=step["rep"],
            status="not_submitted",
            accepted=False,
            sql_status=None,
            result_semantic_ok=False,
            duration_ms=None,
            label=None,
            run_id=None,
            source_step=decision["source_step"],
            error=decision["reason"],
        )
        write(folder / "outcome.json", outcome)
        return outcome
    if not (folder / "plan.json").exists():
        write(folder / "baseline.json", contract)
        write(
            folder / "plan.json",
            dict(
                baseline_sha256=sha(folder / "baseline.json"),
                steps=[step],
                dataset_snapshot_id=DATASET,
                controller=GAC,
                lock=sha(D / "LOCK.json"),
            ),
        )
    if not (folder / "journal.sqlite3").exists() and not list(folder.glob("*.sqlite*")):
        j(folder, "init")
    state = json.loads(j(folder, "status"))
    last = state.get("last_attempt")
    sqlfile = D / step["sql"]
    assert sha(sqlfile) == step["sha256"]
    reference = read(D / "oracle" / step["phase"] / f"q{step['q']:02}.json")
    assert reference["sql_sha256"] == step["oracle_sha256"]
    if not last:
        gate(folder)
        if space() < 2600:
            raise RuntimeError("Collector headroom below 2600 MiB")
        label = j(folder, "intent", step["id"])
        previous = None
    else:
        label = last["label"]
        previous = last["state"]
    attempt = folder / label
    attempt.mkdir(exist_ok=True)
    req = dict(
        target_id="gac",
        label=label,
        sql=sqlfile.read_text(),
        dataset_snapshot_id=DATASET,
        logical_question_id=f"TPCH-Q{step['q']:02}",
        query_variant_id=step["phase"],
        timeout_seconds=120,
        result_semantics="unordered_multiset",
        session_settings=SETTINGS,
    )
    if not (attempt / "request.json").exists():
        write(attempt / "request.json", req)
    assert read(attempt / "request.json") == req
    markbeat(operation="submit_or_reconcile", step=step["id"], label=label, run_id=None)
    if last and last.get("run_id"):
        current = fetch(api, "/v1/runs/" + last["run_id"])
    elif last:
        hits = [
            x for x in fetch(api, "/v1/runs?limit=500")["runs"] if x["label"] == label
        ]
        if len(hits) != 1:
            raise RuntimeError(
                f"Unresolved intent {label}, inspect controller before resubmission"
            )
        current = fetch(api, "/v1/runs/" + hits[0]["run_id"])
        received = fetch(
            api, "/v1/runs/" + current["run_id"] + "/artifacts/request.json"
        )
        for key in (
            "target_id",
            "label",
            "timeout_seconds",
            "dataset_snapshot_id",
            "session_settings",
            "result_semantics",
        ):
            if received.get(key) != req[key]:
                raise RuntimeError("Reconciled request differs on " + key)
        for key in ("logical_question_id", "query_variant_id"):
            if received.get("query_identity", {}).get(key) != req[key]:
                raise RuntimeError("Query identity mismatch")
        if received["sql"].strip().rstrip(";") != req["sql"].strip().rstrip(";"):
            raise RuntimeError("SQL mismatch")
    else:
        current = api("/v1/runs", req)
    rid = current["run_id"]
    while True:
        write(attempt / "latest.json", current)
        if previous not in ("verified", "closed"):
            j(folder, "observe", label, attempt / "latest.json")
        markbeat(
            operation=current["phase"],
            step=step["id"],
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
    markbeat(operation="archive_and_check", step=step["id"], run_id=rid)
    state, diag = archive(attempt, rid)
    ex = state.get("execution") or {}
    semantic = all(
        ex.get(k) == reference.get(k)
        for k in (
            "result_sha256",
            "result_row_count",
            "result_semantics",
            "canonicalization_version",
        )
    )
    accepted = bool(
        state["status"] == "complete"
        and semantic
        and diag.get("valid")
        and diag.get("complete")
        and diag.get("capture_quality") == "complete"
    )
    outcome = dict(
        step=step["id"],
        phase=step["phase"],
        q=step["q"],
        rep=step["rep"],
        label=label,
        run_id=rid,
        status=state["status"],
        error=state.get("error"),
        sql_status=ex.get("status"),
        duration_ms=ex.get("duration_ms"),
        result_semantic_ok=semantic,
        reference_sha256=reference["result_sha256"],
        result_sha256=ex.get("result_sha256"),
        returned_rows=ex.get("result_row_count"),
        accepted=accepted,
        **diag,
    )
    write(attempt / "quality.json", outcome)
    if accepted and previous != "verified":
        write(
            attempt / "receipt.json",
            dict(
                accepted=True,
                run_id=rid,
                trace_file="trace.json",
                trace_sha256=diag["trace_sha256"],
                quality="quality.json",
            ),
        )
        j(folder, "verify", label, attempt / "receipt.json")
    elif not accepted and state["status"] == "complete" and previous != "closed":
        j(
            folder,
            "close",
            label,
            "See quality.json for SQL equivalence and evidence checks",
        )
    gate(folder)
    write(folder / "outcome.json", outcome)
    if "server closed the connection unexpectedly" in diag.get("stderr_tail", ""):
        from incident import record

        if not record(outcome):
            raise RuntimeError("Connection loss requires diagnosis before continuing")
    return outcome


def main():
    phase = sys.argv[1]
    assert phase in ("pilot", "main")
    assert_lock()
    check_lock()
    if phase == "main":
        assert read(D / "pilot-gate.json")["passed"]
    raw = capture()
    write(D / f"{phase}-start-{time.time_ns()}.json", raw)
    if stable(raw, False) != stable(read(D / "initial.json"), False):
        raise RuntimeError("Original configuration drift before phase")
    cfg = D / "measurement-baseline.json"
    actual = probe()
    if not cfg.exists():
        write(cfg, {"scopes": {"dataset": {"expected": actual}}})
    assert read(cfg)["scopes"]["dataset"]["expected"] == actual
    rows = [r for r in read(D / "schedule.json") if r["phase"] == phase]
    k, token, h = config()
    (D / "runs").mkdir(exist_ok=True)
    with controller(k, h[GAC], token) as api, heartbeat(D) as beat:
        active = [
            r
            for r in fetch(api, "/v1/runs?limit=500")["runs"]
            if r["status"] not in FINAL
        ]
        known = set(p.parent.name for p in (D / "runs").glob("*/*/request.json"))
        if any(r.get("label") not in known for r in active):
            raise RuntimeError("Foreign active capture")
        results = []
        for i, step in enumerate(rows):
            res = run_step(api, step, read(cfg), beat)
            results.append(res)
            print(
                f"{i + 1}/{len(rows)}",
                step["id"],
                res["status"],
                res["accepted"],
                res["duration_ms"],
                res.get("regional_roots"),
                flush=True,
            )
            write(D / f"{phase}-progress.json", results)
        end = capture()
        write(D / f"{phase}-end.json", end)
        assert stable(raw, True) == stable(end, True)
        if phase == "pilot":
            passed = (
                any(r["accepted"] and r.get("regional_roots", 0) > 0 for r in results)
                and not any(
                    r["sql_status"] == "complete" and not r["result_semantic_ok"]
                    for r in results
                )
                and space() > 2600
            )
            write(
                D / "pilot-gate.json",
                dict(passed=passed, results=results, free_mb=space()),
            )
            if not passed:
                raise RuntimeError("Pilot gate requires diagnosis")
        mark(
            phase,
            {"steps": len(results), "accepted": sum(r["accepted"] for r in results)},
        )


if __name__ == "__main__":
    main()
