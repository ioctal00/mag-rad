#!/usr/bin/env python3
"""Audit boundary relation identity in retained canonical trace documents."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path
from typing import TextIO


BOUNDARY_RELATIONS = {"dispatches_to", "citus_task", "member_of_transfer_batch"}


def open_text(path: Path) -> TextIO:
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def audit(dataset: Path) -> dict[str, object]:
    captures_path = dataset / "corpus-captures.csv"
    with captures_path.open(newline="", encoding="utf-8") as handle:
        captures = list(csv.DictReader(handle))
    eligible = [row for row in captures if row["distributed_trace_eligible"] == "1"]
    duplicate_documents: list[str] = []
    missing_ref_documents: list[str] = []
    for row in eligible:
        trace_path = (dataset / row["trace_document_ref"]).resolve()
        with open_text(trace_path) as handle:
            document = json.load(handle)
        refs = [
            str(relation.get("relation_ref") or "")
            for relation in document.get("canonical_trace", {}).get("relation_evidence", [])
            if relation.get("relation") in BOUNDARY_RELATIONS
        ]
        if any(not relation_ref for relation_ref in refs):
            missing_ref_documents.append(row["capture_id"])
        if len(refs) != len(set(refs)):
            duplicate_documents.append(row["capture_id"])
    return {
        "schema_version": "citracer-corpus-boundary-relation-audit-v1",
        "eligible_trace_count": len(eligible),
        "checked_trace_count": len(eligible),
        "duplicate_boundary_relation_document_count": len(duplicate_documents),
        "missing_boundary_relation_ref_document_count": len(missing_ref_documents),
        "duplicate_boundary_relation_documents": duplicate_documents,
        "missing_boundary_relation_ref_documents": missing_ref_documents,
        "valid": not duplicate_documents and not missing_ref_documents,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.dataset)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if result["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
