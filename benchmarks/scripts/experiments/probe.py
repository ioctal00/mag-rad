"""Check a trusted baseline contract using a fresh libpq service login per scope."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def check(scope):
    # Each SQL statement is a trusted SELECT returning one non-null JSON object.
    query = scope["sql"].strip().removesuffix(";")
    env = {**os.environ, "PGSERVICE": scope["service"], "PGCONNECT_TIMEOUT": "5"}
    sql = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + query + ";\nROLLBACK;"
    result = subprocess.run(["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                            input=sql, text=True, capture_output=True, timeout=40, env=env)
    if result.returncode:
        raise ValueError(f"psql exited {result.returncode}")
    observed = json.loads(result.stdout)
    expected = scope["expected"]
    if not isinstance(expected, dict) or not expected:
        raise ValueError("expected must be a nonempty JSON object")
    return {"observed": observed, "expected": expected,
            "ok": json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("contract", type=Path)
    p.add_argument("--nonce", required=True, help="challenge printed by journal invalidate")
    args = p.parse_args()
    raw = args.contract.read_bytes()
    scopes = json.loads(raw)["scopes"]
    if not isinstance(scopes, dict) or not scopes:
        raise ValueError("provide at least one named scope")
    findings = {}
    for name, scope in scopes.items():
        try:
            findings[name] = check(scope)
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            findings[name] = {"ok": False, "error": str(exc)}
    ok = all(item["ok"] for item in findings.values())
    print(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "ok": ok, "scopes": findings,
                      "contract_sha256": hashlib.sha256(raw).hexdigest(), "nonce": args.nonce},
                     indent=2, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
