"""Run trusted pgbench custom SQL scripts in the supplied order using libpq settings."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
import uuid


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("files", nargs="*", type=Path)
    p.add_argument("--sql", help="one literal SQL workload instead of files")
    p.add_argument("--out", required=True, type=Path, help="new output directory")
    p.add_argument("--clients", type=int, default=1)
    p.add_argument("--jobs", type=int, default=1)
    period = p.add_mutually_exclusive_group()
    period.add_argument("--transactions", type=int, help="transactions per client per file (default 1)")
    period.add_argument("--seconds", type=int, help="seconds per file")
    p.add_argument("--rate", type=float, help="offered TPS across all clients")
    p.add_argument("--deadline", type=int, default=120, help="hard timeout in seconds per file")
    args = p.parse_args()
    if bool(args.files) == bool(args.sql):
        p.error("supply ordered SQL files or --sql")
    if not 1 <= args.jobs <= args.clients or args.deadline <= 0 or any(
        n is not None and not n > 0 for n in (args.seconds, args.transactions, args.rate)
    ):
        p.error("invalid duration, rate or client/job count")
    if args.seconds and args.deadline <= args.seconds:
        p.error("--deadline must exceed --seconds to allow startup and shutdown")
    if not (os.getenv("PGSERVICE") or os.getenv("PGDATABASE")):
        p.error("set PGSERVICE or PGDATABASE for the benchmark connection")
    inputs = [(path.name, path.read_bytes()) for path in args.files] if args.files else [
        ("inline.sql", args.sql.encode())
    ]
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    app = os.environ.get("BENCH_APPNAME") or ("bench-" + uuid.uuid4().hex[:12])
    env = {**os.environ, "PGAPPNAME": app, "LC_ALL": "C", "PGOPTIONS":
           os.getenv("PGOPTIONS", "") + f" -c default_transaction_read_only=on -c statement_timeout={args.deadline}s"}
    version = subprocess.check_output(["pgbench", "--version"], text=True, env=env).strip()
    slots = [{"name": name, "sha256": hashlib.sha256(body).hexdigest()} for name, body in inputs]
    save(out / "plan.json", {"slots": slots, "application_name": app, "pgbench": version,
                             "deadline_seconds_per_slot": args.deadline})
    for i, (_, sql) in enumerate(inputs, 1):
        slot = out / f"{i:04d}"
        slot.mkdir()
        (slot / "query.sql").write_bytes(sql)
        cmd = ["pgbench", "-n", "-c", str(args.clients), "-j", str(args.jobs),
               "-l", "--log-prefix=txn", "-f", "query.sql"]
        cmd += ["-T", str(args.seconds)] if args.seconds else ["-t", str(args.transactions or 1)]
        if args.rate is not None:
            cmd += ["-R", str(args.rate)]
        start = time.time()
        record = {"status": "running", "started_at_unix": start, "command": cmd}
        path = slot / "status.json"
        save(path, record)
        try:
            with (slot / "pgbench.txt").open("wb") as output:
                proc = subprocess.run(cmd, cwd=slot, env=env, timeout=args.deadline,
                                      stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            summary = (slot / "pgbench.txt").read_text(errors="replace")
            failures = re.search(r"^number of failed transactions:\s*(\d+)", summary, re.M)
            processed = re.search(r"^number of transactions actually processed:\s*(\d+)", summary, re.M)
            count = int(processed[1]) if processed else 0
            expected = args.clients * (args.transactions or 1)
            ok = bool(proc.returncode == 0 and failures and int(failures[1]) == 0
                      and count > 0 and (args.seconds or count == expected))
            record.update(status="complete" if ok else "failed", exit_code=proc.returncode)
        except subprocess.TimeoutExpired:
            record["status"] = "timeout"
        finally:
            record["finished_at_unix"] = time.time()
            if record["status"] == "running":
                record["status"] = "interrupted"
            save(path, record)
        print(f"{i}/{len(slots)} {slots[i-1]['name']} {record['status']}", flush=True)
        if record["status"] != "complete":
            raise SystemExit(1)


if __name__ == "__main__":
    def stop(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    main()
