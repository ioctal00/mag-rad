#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compress completed campaign traces and remove redundant derived files."
        )
    )
    parser.add_argument("campaign", type=Path)
    parser.add_argument(
        "--keep-full",
        action="append",
        default=[],
        metavar="EXECUTION_ID",
        help="Keep one execution's complete run directory; may be repeated.",
    )
    args = parser.parse_args()

    report = compact_campaign(args.campaign.resolve(), set(args.keep_full))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def compact_campaign(campaign: Path, keep_full: set[str]) -> dict[str, Any]:
    analysis_summary = campaign / "analysis" / "analysis-summary.json"
    if not analysis_summary.is_file():
        raise FileNotFoundError(
            "campaign analysis is required before compaction: "
            f"{analysis_summary}"
        )
    analysis = read_object(analysis_summary)
    summary = mapping(analysis.get("summary"))
    if not summary.get("ready_for_larger_campaign"):
        raise ValueError("refusing to compact a campaign that did not pass readiness checks")

    run_dirs = sorted((campaign / "captures").glob("repetition-*/runs/*"))
    if not run_dirs:
        direct = campaign / "captures" / "runs"
        run_dirs = sorted(path for path in direct.glob("*") if path.is_dir())

    compressed_count = 0
    compacted_count = 0
    kept_full_count = 0
    bytes_before = directory_size(campaign)
    seen_execution_ids: set[str] = set()

    for run_dir in run_dirs:
        if not run_dir.is_dir():
            continue
        execution_id = run_dir.name
        seen_execution_ids.add(execution_id)
        if execution_id in keep_full:
            kept_full_count += 1
            continue

        trace_path = run_dir / "trace" / "trace-document.json"
        compressed_path = trace_path.with_suffix(trace_path.suffix + ".gz")
        if trace_path.is_file():
            gzip_file(trace_path, compressed_path)
            trace_path.unlink()
            compressed_count += 1
        elif not compressed_path.is_file():
            raise FileNotFoundError(f"trace document is missing in {run_dir}")

        # Collector inputs are not redundant: future reconstruction can use
        # evidence omitted from the current graph. Only rendered views are disposable.
        for redundant in (run_dir / "views",):
            if redundant.exists():
                shutil.rmtree(redundant)
        compacted_count += 1

    unknown_keep = sorted(keep_full - seen_execution_ids)
    if unknown_keep:
        raise ValueError(f"unknown --keep-full execution IDs: {unknown_keep}")

    for comparison in sorted((campaign / "captures").glob("**/comparisons/*.json")):
        compressed = comparison.with_suffix(comparison.suffix + ".gz")
        gzip_file(comparison, compressed)
        comparison.unlink()

    bytes_after = directory_size(campaign)
    report = {
        "schema": "citracer-campaign-compaction",
        "campaign": str(campaign),
        "run_directory_count": len(run_dirs),
        "compacted_run_count": compacted_count,
        "kept_full_run_count": kept_full_count,
        "newly_compressed_trace_count": compressed_count,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "bytes_removed": bytes_before - bytes_after,
        "compression_ratio": bytes_after / bytes_before if bytes_before else 1.0,
        "keep_full_execution_ids": sorted(keep_full),
        "interpretation": (
            "Every compacted run retains its complete canonical trace as gzip JSON. "
            "Collector sources and raw captures are preserved when present; "
            "only pre-rendered view copies were removed. Missing historical "
            "sources cannot be recovered by compaction."
        ),
    }
    output = campaign / "analysis" / "compaction-summary.json"
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def gzip_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    with source.open("rb") as input_handle, temporary.open("wb") as raw_output:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw_output,
            compresslevel=6,
            mtime=0,
        ) as output_handle:
            shutil.copyfileobj(input_handle, output_handle)
    temporary.replace(destination)


def directory_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def read_object(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"expected JSON object in {path}")
    return value


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


if __name__ == "__main__":
    raise SystemExit(main())
