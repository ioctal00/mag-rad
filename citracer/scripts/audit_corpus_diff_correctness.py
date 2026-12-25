#!/usr/bin/env python3
"""Check corpus diff output against manifests and upstream state accounts."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def split_set(value: str) -> set[str]:
    return {item for item in value.split("|") if item}


def number(value: str) -> float | None:
    return None if value == "" else float(value)


def load_manifests(specs_root: Path) -> dict[str, dict[str, Any]]:
    comparisons: dict[str, dict[str, Any]] = {}
    for panel_path in sorted(specs_root.glob("shard-*/panel.json")):
        campaign_id = panel_path.parent.name
        panel = json.loads(panel_path.read_text(encoding="utf-8"))
        for comparison in panel.get("comparisons", []):
            comparison_id = f"{campaign_id}:{comparison['comparison_id']}"
            comparisons[comparison_id] = {
                **comparison,
                "campaign_id": campaign_id,
                "comparison_id": comparison_id,
                "before_state_id": f"{campaign_id}:{comparison['before_execution_id']}",
                "after_state_id": f"{campaign_id}:{comparison['after_execution_id']}",
                "action_id": comparison.get("declared_action", {}).get("action_id", ""),
            }
    return comparisons


def audit(
    dataset: Path, specs_root: Path
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    manifests = load_manifests(specs_root)
    summaries = {row["comparison_id"]: row for row in read_csv(dataset / "corpus-diff-summary.csv")}
    states = {row["state_id"]: row for row in read_csv(dataset / "corpus-state-eligibility.csv")}
    measurements = {
        (row["state_id"], row["measurement"]): row
        for row in read_csv(dataset / "corpus-account-measurements.csv")
    }
    repeat_rows = read_csv(dataset / "corpus-repeat-controls.csv")
    changes_by_comparison: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in read_csv(dataset / "corpus-diff-changes.csv"):
        changes_by_comparison[row["comparison_id"]].append(row)
    candidate_names = set(
        json.loads((dataset / "corpus-summary.json").read_text(encoding="utf-8"))[
            "candidate_measurements"
        ]
    )

    checks: list[dict[str, Any]] = []
    family_stats: dict[str, Counter[str]] = defaultdict(Counter)
    for comparison_id, manifest in sorted(manifests.items()):
        errors: list[str] = []
        summary = summaries.get(comparison_id)
        if summary is None:
            checks.append({
                "comparison_id": comparison_id,
                "action_id": manifest["action_id"],
                "result_contract_passed": 0,
                "morphology_consistent": 0,
                "candidate_measurements_consistent": 0,
                "missing_value_semantics_consistent": 0,
                "check_status": "failed",
                "issues": "missing diff summary",
            })
            continue

        before_state = states[manifest["before_state_id"]]
        after_state = states[manifest["after_state_id"]]
        expected_morphology_change = split_set(before_state["mechanisms"]) != split_set(
            after_state["mechanisms"]
        )
        reported_morphology_change = summary["morphology_changed"] == "True"
        morphology_consistent = expected_morphology_change == reported_morphology_change
        if not morphology_consistent:
            errors.append("morphology flag differs from endpoint mechanism sets")

        result_contract_passed = summary["result_check_status"] == "passed"
        if not result_contract_passed:
            errors.append("result contract did not pass")

        candidate_changes = {
            row["measurement"]: row
            for row in changes_by_comparison.get(comparison_id, [])
            if row["measurement"] in candidate_names
        }
        candidate_consistent = True
        missing_semantics_consistent = True
        observed_change_count = 0
        unavailable_change_count = 0
        for measurement_name in sorted(candidate_names):
            before = measurements.get((manifest["before_state_id"], measurement_name))
            after = measurements.get((manifest["after_state_id"], measurement_name))
            before_value = number(before["median"]) if before else None
            after_value = number(after["median"]) if after else None
            change = candidate_changes.get(measurement_name)
            should_change = before_value != after_value
            if should_change:
                observed_change_count += 1
                if change is None:
                    candidate_consistent = False
                    errors.append(f"missing change row for {measurement_name}")
                    continue
                actual_before = number(change["before_median"])
                actual_after = number(change["after_median"])
                if actual_before != before_value or actual_after != after_value:
                    candidate_consistent = False
                    errors.append(f"endpoint medians differ for {measurement_name}")
                if before_value is None or after_value is None:
                    unavailable_change_count += 1
                    expected_status = "only_after" if before_value is None else "only_before"
                    if change["status"] != expected_status:
                        missing_semantics_consistent = False
                        errors.append(f"wrong availability status for {measurement_name}")
                    missing_side = (
                        change["before_median"]
                        if before_value is None
                        else change["after_median"]
                    )
                    if missing_side != "":
                        missing_semantics_consistent = False
                        errors.append(f"missing {measurement_name} was materialized as a value")
                elif change["status"] != "comparable":
                    candidate_consistent = False
                    errors.append(f"observed {measurement_name} is not comparable")
                else:
                    if before_value != 0 and after_value == 0:
                        expected_direction = "removed"
                    elif before_value == 0 and after_value != 0:
                        expected_direction = "introduced"
                    else:
                        expected_direction = (
                            "increased" if after_value > before_value else "decreased"
                        )
                    if change["change_kind"] != expected_direction:
                        candidate_consistent = False
                        errors.append(f"wrong direction for {measurement_name}")
            elif change is not None:
                candidate_consistent = False
                errors.append(f"unchanged {measurement_name} has a change row")

        action = manifest["action_id"]
        family_stats[action]["comparison_count"] += 1
        family_stats[action]["result_contract_passed"] += int(result_contract_passed)
        family_stats[action]["morphology_changed"] += int(reported_morphology_change)
        family_stats[action]["observed_candidate_changes"] += observed_change_count
        family_stats[action]["availability_changes"] += unavailable_change_count
        checks.append(
            {
                "comparison_id": comparison_id,
                "action_id": action,
                "result_contract_passed": int(result_contract_passed),
                "morphology_consistent": int(morphology_consistent),
                "candidate_measurements_consistent": int(candidate_consistent),
                "missing_value_semantics_consistent": int(missing_semantics_consistent),
                "check_status": "passed" if not errors else "failed",
                "issues": "|".join(errors),
            }
        )

    family_rows = [
        {"action_id": action, **dict(sorted(counts.items()))}
        for action, counts in sorted(family_stats.items())
    ]
    summary = {
        "schema_version": "citracer-corpus-diff-correctness-audit-v1",
        "declared_comparison_count": len(manifests),
        "diff_summary_count": len(summaries),
        "passed_comparison_count": sum(row["check_status"] == "passed" for row in checks),
        "failed_comparison_count": sum(row["check_status"] != "passed" for row in checks),
        "result_contract_passed_count": sum(row["result_contract_passed"] for row in checks),
        "morphology_consistent_count": sum(row["morphology_consistent"] for row in checks),
        "candidate_measurements_consistent_count": sum(
            row["candidate_measurements_consistent"] for row in checks
        ),
        "missing_value_semantics_consistent_count": sum(
            row["missing_value_semantics_consistent"] for row in checks
        ),
        "reported_morphology_changed_count": sum(
            row["morphology_changed"] == "True" for row in summaries.values()
        ),
        "reported_morphology_unchanged_count": sum(
            row["morphology_changed"] == "False" for row in summaries.values()
        ),
        "repeat_control_count": len(repeat_rows),
        "repeat_controls_with_stable_morphology": sum(
            row["morphology_stable"] == "1" for row in repeat_rows
        ),
        "scope": (
            "Consistency of generated diffs with declared manifests and upstream state-level "
            "mechanism/account values; this is not a causal-performance validation."
        ),
    }
    return checks, family_rows, summary


def write_report(output_dir: Path, summary: dict[str, Any]) -> None:
    text = f"""# Corpus diff correctness audit

This compact audit checks every declared comparison against two inputs that precede
the rendered diff: the scenario manifest and the state-level physical account.
It does not use runtime change as an expected physical outcome and does not claim
causality.

## Result

- Declared comparisons: {summary['declared_comparison_count']}
- Fully consistent comparisons: {summary['passed_comparison_count']}
- Passed result contracts: {summary['result_contract_passed_count']}
- Morphology flags consistent with endpoint mechanism sets: {summary['morphology_consistent_count']}
- Candidate deltas consistent with endpoint accounts: {summary['candidate_measurements_consistent_count']}
- Missing values preserved as unavailable: {summary['missing_value_semantics_consistent_count']}
- Stable repeat-control morphology: {summary['repeat_controls_with_stable_morphology']}/{summary['repeat_control_count']}
- Declared pairs with a mechanism-set change: {summary['reported_morphology_changed_count']}
- Declared pairs without a mechanism-set change: {summary['reported_morphology_unchanged_count']}

`comparison-checks.csv` is the per-pair audit trail. `action-family-summary.csv`
summarizes the manifest-declared intervention families without treating the action
name itself as proof that a particular physical metric had to change.
"""
    boundary_audit = output_dir / "boundary-relation-audit.json"
    if boundary_audit.is_file():
        boundary = json.loads(boundary_audit.read_text(encoding="utf-8"))
        text += (
            "\n`boundary-relation-audit.json` separately scanned "
            f"{boundary['checked_trace_count']} retained distributed trace documents; "
            f"{boundary['duplicate_boundary_relation_document_count']} had duplicate "
            "boundary relation references and "
            f"{boundary['missing_boundary_relation_ref_document_count']} had missing references.\n"
        )
    (output_dir / "README.md").write_text(text, encoding="utf-8")


def write_hashes(output_dir: Path) -> None:
    files = sorted(
        path
        for path in output_dir.iterdir()
        if path.is_file() and path.name != "SHA256SUMS"
    )
    lines = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in files]
    (output_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("specs_root", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    checks, families, summary = audit(args.dataset, args.specs_root)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        args.output_dir / "comparison-checks.csv",
        checks,
        [
            "comparison_id", "action_id", "result_contract_passed", "morphology_consistent",
            "candidate_measurements_consistent", "missing_value_semantics_consistent",
            "check_status", "issues",
        ],
    )
    write_csv(
        args.output_dir / "action-family-summary.csv",
        families,
        [
            "action_id", "comparison_count", "result_contract_passed", "morphology_changed",
            "observed_candidate_changes", "availability_changes",
        ],
    )
    (args.output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    write_report(args.output_dir, summary)
    write_hashes(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["failed_comparison_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
