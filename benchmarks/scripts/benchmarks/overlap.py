"""Check overlap with an execution.json window. For unthrottled raw pgbench logs."""
import argparse
import json
import math
from pathlib import Path


def describe(window, logs):
    start, end = (float(window[k]) for k in ("started_at_unix", "finished_at_unix"))
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError("invalid execution window")
    intervals = []
    total = 0
    for path in logs:
        with path.open() as stream:
            for line in stream:
                fields = line.split()
                if len(fields) != 6:
                    raise ValueError("expected six fields from successful, unthrottled raw transactions")
                _, _, latency_us, _, seconds, micros = map(int, fields)
                if latency_us <= 0 or not 0 <= micros < 1_000_000:
                    raise ValueError("invalid transaction time")
                finished = seconds + micros / 1_000_000
                lo = max(start, finished - latency_us / 1_000_000)
                hi = min(end, finished)
                total += 1
                if lo < hi:
                    intervals.append((lo, hi))
    covered = 0.0
    cursor = start
    for lo, hi in sorted(intervals):
        covered += max(0, hi - max(lo, cursor))
        cursor = max(cursor, hi)
    return {"background_transactions_logged": total, "overlapping_transactions": len(intervals),
            "execution_window_ms": (end-start)*1000, "covered_window_ms": covered*1000,
            "covered_fraction": covered/(end-start)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("execution", type=Path)
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()
    result = describe(json.loads(args.execution.read_bytes()), args.logs)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["overlapping_transactions"] else 1)
