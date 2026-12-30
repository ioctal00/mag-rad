"""Operacije na GAC-u. Skripta se šalje kroz SSH i prima samo parametre mjerenja."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

PSQL = ["psql", "-X", "-w", "-h", "127.0.0.1", "-U", "postgres", "-d", "analytics"]
BACKGROUND_SQL = "SELECT count(*) FROM pg_catalog.pg_class;"


def direct(args, tmp):
    sys.path.insert(0, "/opt/citracer-controller/src")
    from citracer.control.execution import canonical_result_evidence, stream_query_result

    sql, memory, label = args["sql"], args["memory"], args["label"]
    if memory not in ("4MB", "64kB"):
        raise ValueError(memory)
    null = "__NULL_" + hashlib.sha256(label.encode()).hexdigest()[:24] + "__"
    script = ("SET application_name='citracer-paired-idle'; SET postgres_fdw.application_name='%a'; "
              "SET statement_timeout='90s'; SET default_transaction_read_only=on; BEGIN READ ONLY; "
              f"SET LOCAL work_mem='{memory}'; " + sql.strip().rstrip(";") + "; COMMIT;")
    cmd = [*PSQL, "-q", "--csv", "-P", f"null={null}", "-v", "ON_ERROR_STOP=1", "-c", script]
    err = tmp / "stderr"
    if os.environ.get("CITRACER_STREAM_RESULTS") == "1":
        start = time.time()
        doc = stream_query_result(cmd, stderr_path=err, started_at=start, timeout_seconds=90,
                                  trace_id=label, sql=sql, declared_semantics=None, null_marker=null,
                                  result_description={"availability": "missing"})
        if doc["status"] != "complete":
            raise ValueError(doc["status"])
        return {k: doc[k] for k in ("started_at_unix", "finished_at_unix", "duration_ms",
                                     "result_sha256", "result_row_count")}
    dest = tmp / "result.csv"
    with dest.open("wb") as out, err.open("wb") as stderr:
        start = time.time()
        subprocess.run(cmd, check=True, timeout=90, stdout=out, stderr=stderr)
        end = time.time()
    ev = canonical_result_evidence(dest.read_bytes(), sql=sql, declared_semantics=None,
                                   null_marker=null, result_description={"availability": "missing"})
    return dict(started_at_unix=start, finished_at_unix=end, duration_ms=(end-start)*1000,
                result_sha256=ev["result_sha256"], result_row_count=ev["result_row_count"])


def background(args, tmp):
    tag = args["label"]
    if not re.fullmatch(r"[a-z0-9-]+", tag):
        raise ValueError(tag)
    script = tmp / "bg.sql"
    script.write_text(BACKGROUND_SQL)
    env = dict(os.environ, PGAPPNAME=tag, PGOPTIONS="-c default_transaction_read_only=on")
    cmd = ["pgbench", "-n", "-h", "127.0.0.1", "-U", "postgres", "-d", "analytics",
           "-c", "4", "-j", "4", "-T", "30", "-l", "--log-prefix=txn", "-f", str(script)]
    with subprocess.Popen(cmd, cwd=tmp, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True) as proc:
        deadline = time.monotonic() + 8
        probe = f"SELECT count(*) FROM pg_stat_activity WHERE application_name='{tag}'"
        while time.monotonic() < deadline and proc.poll() is None:
            n = subprocess.check_output([*PSQL, "-Atc", probe], text=True).strip()
            if n == "4":
                break
            time.sleep(0.1)
        else:
            raise ValueError("Nisu evidentirane četiri pozadinske konekcije.")
        time.sleep(1)
        print("READY", flush=True)
        stdout, _ = proc.communicate(timeout=45)
        if proc.returncode:
            raise RuntimeError(stdout)
    first, last, lats = math.inf, 0.0, []
    for path in tmp.glob("txn.*"):
        with path.open() as f:
            for line in f:
                fields = line.split()
                latency = int(fields[2])
                end = int(fields[4]) + int(fields[5]) / 1e6
                first = min(first, end - latency / 1e6)
                last = max(last, end)
                lats.append(latency)
    lats.sort()
    count = int(re.search(r"transactions actually processed: (\d+)", stdout)[1])
    failed = int(re.search(r"failed transactions: (\d+)", stdout)[1])
    if len(lats) != count or failed or not count:
        raise ValueError((len(lats), count, failed))
    return dict(tps=float(re.search(r"tps = ([0-9.]+)", stdout)[1]), transactions=count,
                failed=failed, p95_ms=lats[math.ceil(.95 * count)-1]/1000,
                start_unix=first, end_unix=last, clients=4, window_seconds=30)


def inspect_capture(args):
    directory = Path("/var/lib/citracer-controller/runs") / args["id"]
    raw = (directory / "source/collector-bundle.json").read_bytes()
    bundle = json.loads(raw)
    queues = [e.get("queue_status_delta", {}) for group in bundle["capture_diagnostics"].values()
              if isinstance(group, list) for e in group]
    return dict(bundle_sha256=hashlib.sha256(raw).hexdigest(), queue_records=len(queues),
                queue_loss=any(q.get("loss_observed") for q in queues),
                capture_quality=bundle["instrumentation"]["capture_quality"]["status"])


if __name__ == "__main__":
    action = sys.argv[1]
    args = json.loads(base64.b64decode(sys.argv[2]))
    with tempfile.TemporaryDirectory() as temp:
        if action == "inspect":
            result = inspect_capture(args)
        elif action == "background":
            result = background(args, Path(temp))
        else:
            result = direct(args, Path(temp))
    print(json.dumps(result), flush=True)
