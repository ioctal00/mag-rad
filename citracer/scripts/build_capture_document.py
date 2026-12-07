#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

from citracer.trace.document import build_trace_document


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a Citracer document from one run_gac_trace_probe capture."
    )
    parser.add_argument("capture_dir", type=Path)
    parser.add_argument("trace_token")
    parser.add_argument("-o", "--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = read_json(args.capture_dir / "manifest.json")
    trace_dir = args.capture_dir / "traces" / args.trace_token
    bundle = read_json(trace_dir / "trace-bundle.json")
    collected_unix = bundle.get("collected_at_unix") or manifest.get("created_at_unix")
    if isinstance(collected_unix, (int, float)):
        bundle["collected_at"] = (
            dt.datetime.fromtimestamp(collected_unix, tz=dt.UTC).isoformat().replace("+00:00", "Z")
        )
    bundle.setdefault("query_run_id", args.trace_token)
    bundle.setdefault("gac_plan_source_path", f"queries/{args.trace_token}/stdout.txt")
    coordinators = {
        str(item.get("logical_region")): str(item.get("name"))
        for item in manifest.get("coordinators", [])
        if item.get("logical_region") and item.get("name")
    }
    for record in bundle.get("regional_plans", []):
        region = str(record.get("region") or "")
        host = coordinators.get(region)
        if host:
            record.setdefault("source_path", f"logs/{host}.log")
    for record in bundle.get("worker_actual_plans", []):
        host = record.get("worker_host")
        if host:
            record.setdefault("source_path", f"logs/{host}.log")

    document = build_trace_document(bundle)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(args.output)
    return 0


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"expected JSON object: {path}")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
