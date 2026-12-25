"""Resume the extension under the shared topology lock or inspect the current checkpoint."""

import argparse
import fcntl
import json
import os
import time

from scope import D, shared as c
from prepare import existing_script, prepare


def marked(name):
    return (D / "checkpoint" / (name + ".json")).is_file()


def finish():
    c.assert_lock()
    assert marked("main")
    from network import stop
    from limit import restore, status

    status()
    if not marked("meter-restored"):
        from bulk import measure
        from regionalna_kontrola import register, measure as regional_join

        measure()
        register()
        regional_join()
        time.sleep(2)
        stop()
    if not marked("population-after"):
        existing_script("postflight.py")
    if not marked("controller-restored"):
        restore()
    if not marked("restored"):
        existing_script("cleanup.py")
    if not marked("config-end"):
        existing_script("config_copy.py", "end")


def status():
    rows = [c.read(p) for p in (D / "runs").glob("*/outcome.json")]
    beat = c.read(D / "heartbeat.json") if (D / "heartbeat.json").is_file() else {}
    return {
        "planned": 38,
        "terminal": len(rows),
        "correct_sql": sum(
            r.get("sql_status") == "complete" and r.get("result_semantic_ok") is True
            for r in rows
        ),
        "correct_and_complete": sum(r["accepted"] for r in rows),
        "current": beat,
        "restored": marked("restored"),
        "meters_restored": marked("meter-restored"),
        "controller_restored": marked("controller-restored"),
        "config_files_restored": marked("config-end"),
    }


def resume():
    if (
        marked("config-end")
        and marked("meter-restored")
        and marked("controller-restored")
    ):
        print(json.dumps(status()))
        return
    with (D.parent / "eu-us-apac-gac-vps.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        holder = D / "lock-holder.pid"
        holder.write_text(str(os.getpid()))
        try:
            if not marked("main"):
                prepare()
                from network import start, calibrate

                if not marked("meter"):
                    start()
                if not marked("meter-control"):
                    calibrate()
                if not marked("controller-600"):
                    from limit import apply

                    apply()
                from run import run

                run()
            finish()
        finally:
            if holder.read_text().strip() == str(os.getpid()):
                holder.unlink()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["status", "continue", "finish"])
    op = p.parse_args().action
    if op == "status":
        print(json.dumps(status(), indent=2, ensure_ascii=False))
    elif op == "continue":
        resume()
    else:
        finish()
