"""Preserve operational evidence after an unexpected connection loss and suppress its repeat."""

from checkpoint import capture, stable
import shlex
import sys
import time
from common import D, GAC, read, remote, sha, write


def record(outcome):
    step = outcome["step"]
    original = D / "runs" / step / outcome["label"] / "latest.json"
    state = read(original)
    ex = state["execution"]
    start = int(ex["started_at_unix"]) - 4
    end = int(max(state["finished_at_unix"], ex["finished_at_unix"])) + 4
    command = f"journalctl -k --since=@{start} --until=@{end} --no-pager | grep -Ei 'segfault|out of memory|killed process' || true"
    kernel = remote(GAC, command).decode().splitlines()
    from datetime import datetime, timezone

    lo = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    hi = datetime.fromtimestamp(end + 2, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    logcmd = (
        "tail -8000 /var/log/postgresql/postgresql-18-main.log | "
        + shlex.quote("awk")
        + " -v lo="
        + shlex.quote(lo)
        + " -v hi="
        + shlex.quote(hi)
        + """ 'substr($0,1,19)>=lo && substr($0,1,19)<=hi && /LOG:  (client backend .*terminated by signal|all server processes terminated|database system is ready to accept|database system was not properly shut down)/' """
    )
    pg = remote(GAC, logcmd).decode().splitlines()
    dest = D / "incidents" / step
    write(
        dest / "logs.json",
        dict(
            run_id=outcome["run_id"],
            time_range=[start, end],
            kernel=kernel,
            postgres=pg,
            stderr=outcome.get("stderr_tail"),
        ),
    )
    crash = any(
        "segfault" in v.lower() and "citracer_pg.so" in v for v in kernel
    ) and any("signal 11" in v for v in pg)
    if not crash:
        return False
    snap = capture()
    write(dest / "observed-state.json", snap)
    if stable(snap, False) != stable(read(D / "initial.json"), False):
        raise RuntimeError("Configuration drift after backend recovery")
    if not any("ready to accept" in x for x in pg):
        raise RuntimeError("Recovery not confirmed")
    # The same SQL plus parameterization remains sealed in the original master schedule.
    write(
        dest / "decision.json",
        dict(
            question=outcome["q"],
            source_step=step,
            run_id=outcome["run_id"],
            time=time.time(),
            reason="backend_signal_11_in_instrumentation",
            action="withhold_remaining_same_question",
            database_ready=True,
            cluster_config_matches=True,
            log_sha256=sha(dest / "logs.json"),
        ),
    )
    return True


if __name__ == "__main__":
    print(record(read(D / "runs" / sys.argv[1] / "outcome.json")))
