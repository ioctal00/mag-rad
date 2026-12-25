"""Read progress, resume the existing sealed campaign, or finish an interrupted restoration."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
from common import D, HERE, ROOT, SYS, read


def call(name, *args):
    subprocess.run([sys.executable, str(HERE / name), *args], check=True, cwd=ROOT)


def status():
    if not (D / "schedule.json").exists():
        return {"phase": "before_freeze"}
    rows = read(D / "schedule.json")
    finished = {p.parent.name: read(p) for p in (D / "runs").glob("*/outcome.json")}
    active = []
    for p in sorted((D / "runs").glob("*/journal.sqlite3")):
        if p.parent.name in finished:
            continue
        latest = json.loads(
            subprocess.check_output(
                [sys.executable, str(SYS / "journal.py"), str(p.parent), "status"]
            )
        )
        active.append({"step": p.parent.name, "attempt": latest.get("last_attempt")})
    return {
        "checkpoint": sorted(
            p.stem
            for p in (D / "checkpoint").glob("*.json")
            if not p.stem.startswith(("load-", "data-", "federation-"))
        ),
        "planned": len(rows),
        "terminal": len(finished),
        "main_terminal": sum(r["phase"] == "main" for r in finished.values()),
        "accepted": sum(r["accepted"] for r in finished.values()),
        "next": next((r["id"] for r in rows if r["id"] not in finished), None),
        "active": active,
        "heartbeat": read(D / "heartbeat.json")
        if (D / "heartbeat.json").is_file()
        else None,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("operation", choices=("status", "continue", "restore"))
    a = ap.parse_args()
    if a.operation == "status":
        print(json.dumps(status(), indent=2, ensure_ascii=False))
        return
    if not (D / "checkpoint/initial.json").is_file():
        raise RuntimeError("Initial checkpoint is missing")
    checkpoints = D / "checkpoint"
    completed = (checkpoints / "main.json").is_file()
    published = ROOT / "dokazi/09-tpch-prenos/SHA256SUMS"
    restored = (checkpoints / "restored.json").is_file()
    if (
        restored
        and (checkpoints / "config-end.json").is_file()
        and (not completed or published.is_file())
    ):
        print(
            "Obnova je potvrđena. Sačuvani rezultati dostupni su za offline provjeru."
        )
        return
    with (D.parent / "eu-us-apac-gac-vps.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (D / "lock-holder.pid").write_text(str(os.getpid()) + "\n")
        try:
            if not restored:
                if (
                    checkpoints / "cleanup-intent.json"
                ).exists() or a.operation == "restore":
                    call("cleanup.py", "--interrupt")
                else:
                    if not (checkpoints / "loaded.json").exists():
                        call("load.py")
                    if not (D / "LOCK.json").exists():
                        raise RuntimeError(
                            "Finish SQL and model freeze before collecting"
                        )
                    if not (checkpoints / "oracle.json").exists():
                        call("oracle.py")
                    if not (checkpoints / "pilot.json").exists():
                        call("collect.py", "pilot")
                    if not (checkpoints / "main.json").exists():
                        call("collect.py", "main")
                    if not (checkpoints / "population-after.json").exists():
                        call("postflight.py")
                    if not (checkpoints / "plan-shapes.json").exists():
                        call("plan_shapes.py")
                    call("cleanup.py")
            if not (checkpoints / "config-end.json").is_file():
                call("config_copy.py", "end")
            if (checkpoints / "main.json").exists():
                call("analyze.py")
                call("package.py")
        finally:
            if (D / "lock-holder.pid").read_text().strip() == str(os.getpid()):
                (D / "lock-holder.pid").unlink()


if __name__ == "__main__":
    main()
