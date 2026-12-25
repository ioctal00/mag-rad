from __future__ import annotations

import argparse
import json
from pathlib import Path

from citracer.trace.document import build_trace_document
from citracer.core.model import TraceContractError


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify one or more collector bundles")
    parser.add_argument("bundles", nargs="+", type=Path)
    args = parser.parse_args()
    reports = []
    failed = False
    for path in args.bundles:
        try:
            bundle = json.loads(path.read_text(encoding="utf-8"))
            document = build_trace_document(bundle)
            logical = document["logical_graph"]
            worker = logical["coverage"]["actual_worker_plans"]
            reports.append(
                {
                    "path": str(path),
                    "trace_token": document["trace_token"],
                    "valid": document["validation"]["valid"],
                    "complete": document["validation"]["complete"],
                    "logical_node_count": len(logical["nodes"]),
                    "logical_edge_count": len(logical["edges"]),
                    "expected_tasks": worker["expected_tasks"],
                    "matched_tasks": worker["matched_tasks"],
                    "physical_machine_count": len(document["physical_graph"]["nodes"]),
                    "issues": logical["issues"],
                }
            )
            failed = failed or not document["validation"]["complete"]
        except (OSError, json.JSONDecodeError, TraceContractError) as exc:
            failed = True
            reports.append({"path": str(path), "complete": False, "error": str(exc)})
    print(json.dumps(reports, indent=2, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
