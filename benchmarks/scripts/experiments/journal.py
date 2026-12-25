"""Local campaign journal. The experiment runner owns HTTP calls and baseline checks."""
import argparse
import hashlib
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_bytes())


def initialize(db, directory):
    raw = (directory / "plan.json").read_bytes()
    plan = json.loads(raw)
    require(re.fullmatch(r"[0-9a-f]{64}", plan["baseline_sha256"]), "plan requires baseline_sha256")
    require(hashlib.sha256((directory / "baseline.json").read_bytes()).hexdigest() == plan["baseline_sha256"],
            "baseline.json differs from plan")
    steps = plan["steps"]
    require(isinstance(steps, list) and steps, "plan requires ordered steps")
    ids = [step["id"] for step in steps]
    require(all(isinstance(i, str) and i.strip() for i in ids) and len(set(ids)) == len(ids),
            "step ids must be unique nonempty strings")
    db.execute("CREATE TABLE plan (digest TEXT, prefix TEXT, baseline TEXT, gate TEXT, at REAL, nonce TEXT)")
    db.execute("INSERT INTO plan VALUES (?, ?, ?, 'unchecked', ?, NULL)",
               (hashlib.sha256(raw).hexdigest(), uuid.uuid4().hex[:16], plan["baseline_sha256"], time.time()))
    db.execute("CREATE TABLE steps (id TEXT PRIMARY KEY, pos INTEGER UNIQUE)")
    db.executemany("INSERT INTO steps VALUES (?, ?)", [(key, n) for n, key in enumerate(ids, 1)])
    db.execute("""CREATE TABLE attempts (label TEXT PRIMARY KEY, step TEXT, n INTEGER,
               run_id TEXT UNIQUE, state TEXT, phase TEXT, revision INTEGER, updated REAL,
               UNIQUE(step,n))""")
    db.execute("""CREATE TABLE events (at REAL, label TEXT, event TEXT, detail TEXT)""")


def event(db, label, kind, detail=None):
    db.execute("INSERT INTO events VALUES (?,?,?,?)",
               (time.time(), label, kind, json.dumps(detail, ensure_ascii=False)))


def next_step(db):
    return db.execute("""SELECT * FROM steps WHERE id NOT IN
                      (SELECT step FROM attempts WHERE state='verified') ORDER BY pos LIMIT 1""").fetchone()


def start(db, args):
    require(db.execute("SELECT gate FROM plan").fetchone()[0] == "ok", "baseline gate is not OK")
    step = next_step(db)
    require(step and step["id"] == args.step, "requested step is not the next unverified step")
    last = db.execute("SELECT * FROM attempts WHERE step=? ORDER BY n DESC LIMIT 1",
                      (args.step,)).fetchone()
    require(not last or last["state"] in ("failed", "aborted", "closed"), "reconcile existing attempt first")
    n = last["n"] + 1 if last else 1
    prefix = db.execute("SELECT prefix FROM plan").fetchone()[0]
    label = f"exp-{prefix}-{step['pos']}-{n}"
    db.execute("INSERT INTO attempts VALUES (?,?,?,NULL,'intent',NULL,NULL,?)",
               (label, args.step, n, time.time()))
    event(db, label, "intent")
    return label


def gate(db, args):
    if args.command == "invalidate":
        nonce = uuid.uuid4().hex
        db.execute("UPDATE plan SET gate='dirty', at=?, nonce=?", (time.time(), nonce))
        event(db, None, "dirty", {"nonce": nonce})
        return nonce
    detail = read_json(args.file)
    scopes = detail["scopes"]
    baseline = db.execute("SELECT * FROM plan").fetchone()
    require(baseline["gate"] == "dirty" and detail["nonce"] == baseline["nonce"], "stale baseline probe")
    require(detail["contract_sha256"] == baseline["baseline"], "unexpected baseline contract")
    raw = (args.directory / "baseline.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == baseline["baseline"], "baseline contract changed")
    expected = json.loads(raw)["scopes"]
    matched = bool(expected) and scopes.keys() == expected.keys() and all(
        scopes[k]["ok"] is True and json.dumps(scopes[k]["observed"], sort_keys=True)
        == json.dumps(scope["expected"], sort_keys=True) for k, scope in expected.items()
    )
    state = "ok" if detail["ok"] is True and matched else "drift"
    db.execute("UPDATE plan SET gate=?", (state,))
    event(db, None, state, detail)
    return state


def observe(db, row, path):
    state = read_json(path)
    status, revision, rid = state["status"], state["revision"], state["run_id"]
    require(isinstance(rid, str) and rid and state["label"] == row["label"], "run or label mismatch")
    require(row["run_id"] in (None, rid), "attempt already bound to another run")
    require(status in ("queued", "running", "complete", "failed", "aborted"), "unknown controller status")
    require(row["state"] in ("intent", "queued", "running", status), "terminal attempt or state conflict")
    require(isinstance(revision, int) and revision >= (row["revision"] or 1), "invalid or older revision")
    if revision == row["revision"]:
        require((status, state["phase"]) == (row["state"], row["phase"]), "conflicting revision")
    else:
        require(not (row["state"] == "running" and status == "queued"), "regression to queued")
        event(db, row["label"], status, {"run_id": rid, "phase": state["phase"], "revision": revision})
    db.execute("UPDATE attempts SET run_id=?,state=?,phase=?,revision=?,updated=? WHERE label=?",
               (rid, status, state["phase"], revision, time.time(), row["label"]))


def update(db, args):
    row = db.execute("SELECT * FROM attempts WHERE label=?", (args.label,)).fetchone()
    require(row, "unknown label")
    if args.command == "observe":
        observe(db, row, args.file)
        return
    if args.command == "verify":
        require(row["state"] == "complete", "controller run must be complete")
        receipt = read_json(args.file)
        require(receipt["accepted"] is True and receipt["run_id"] == row["run_id"], "invalid acceptance receipt")
        trace_file = (args.file.parent / receipt["trace_file"]).resolve()
        require(trace_file.is_relative_to(args.file.parent.resolve()), "trace must be retained with receipt")
        with trace_file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(digest == receipt["trace_sha256"], "trace checksum mismatch")
        kind, detail = "verified", receipt
    else:
        require(row["state"] in ("intent", "complete"), "close only a reconciled intent or rejected completed trace")
        require(args.reason.strip(), "record the reconciliation evidence or quality rejection")
        kind, detail = "closed", args.reason
    db.execute("UPDATE attempts SET state=?,updated=? WHERE label=?", (kind, time.time(), args.label))
    event(db, args.label, kind, detail)


def status(db, directory):
    step = next_step(db)
    last = db.execute("SELECT * FROM attempts ORDER BY rowid DESC LIMIT 1").fetchone()
    total = db.execute("SELECT count(*) FROM steps").fetchone()[0]
    done = db.execute("SELECT count(*) FROM attempts WHERE state='verified'").fetchone()[0]
    output = dict(verified=done, total=total, next_step=step["id"] if step else None)
    baseline = db.execute("SELECT gate,at FROM plan").fetchone()
    output["baseline"] = baseline["gate"]
    beat_file = directory / "heartbeat.json"
    if beat_file.is_file():
        beat = read_json(beat_file)
        output["runner"] = beat
        output["runner_heartbeat_age_seconds"] = round(time.time() - beat["updated_unix"], 1)
    output["finished"] = bool(not step and last and baseline["gate"] == "ok" and baseline["at"] >= last["updated"])
    if last:
        output["last_attempt"] = dict(last)
        output["last_update_utc"] = utc(last["updated"])
        output["age_seconds"] = round(time.time() - last["updated"], 1)
        change = db.execute("SELECT max(at) FROM events WHERE label=?", (last["label"],)).fetchone()[0]
        output["last_transition_utc"] = utc(change)
    return json.dumps(output, ensure_ascii=False, indent=2)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    sub.add_parser("invalidate")
    sub.add_parser("gate").add_argument("file", type=Path)
    sub.add_parser("intent").add_argument("step")
    for cmd in ("observe", "verify", "close"):
        s = sub.add_parser(cmd)
        s.add_argument("label")
        if cmd == "close":
            s.add_argument("reason")
        else:
            s.add_argument("file", type=Path)
    args = p.parse_args()
    directory = args.directory.resolve()
    mode = {"init": "rwc", "status": "ro"}.get(args.command, "rw")
    with sqlite3.connect((directory / "journal.sqlite3").as_uri() + "?mode=" + mode, uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN" if args.command == "status" else "BEGIN IMMEDIATE")
        result = None
        if args.command == "init":
            initialize(db, directory)
        elif args.command == "status":
            result = status(db, directory)
        else:
            digest = db.execute("SELECT digest FROM plan").fetchone()[0]
            require(hashlib.sha256((directory / "plan.json").read_bytes()).hexdigest() == digest,
                    "plan changed since init")
            if args.command == "intent":
                result = start(db, args)
            elif args.command in ("invalidate", "gate"):
                result = gate(db, args)
            else:
                update(db, args)
    if result is not None:
        print(result)
        if result == "drift":
            raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        raise SystemExit(str(exc))
