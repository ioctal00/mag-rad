#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from statistics import median
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from citracer.analysis.accounting import build_execution_account  # noqa: E402
from citracer.analysis.diff_evaluation import compare_results  # noqa: E402
from citracer.analysis.regime_features import (  # noqa: E402
    CANDIDATE_REGIME_FEATURES,
    extract_candidate_regime_features,
)
from citracer.comparison.episode import build_execution_episode  # noqa: E402
from citracer.comparison.trial_diff import (  # noqa: E402
    build_trial_diff,
    stable_account_measurements,
)
from citracer.trace.document import prepare_trace_document  # noqa: E402


CANDIDATE_MEASUREMENTS = {
    "end_to_end_ms": "wall_clock.end_to_end_ms",
    "region_to_gac_rows": "dataflow.values.region_to_gac_rows",
    "region_to_gac_payload_bytes": "dataflow.values.region_to_gac_payload_bytes",
    "worker_to_region_payload_bytes": (
        "dataflow.values.worker_to_region_task_payload_bytes"
    ),
    "repartition_transfer_bytes": "dataflow.values.repartition_transfer_bytes",
    "max_statement_temp_written_blocks": (
        "materialization.values.statement_temp_written_blocks_max"
    ),
    "spill_operator_count": "materialization.values.spill_operator_count",
    "worker_input_rows_isf": (
        "distribution.scope_rollups.workers.dimensions.input_rows.values.isf"
    ),
    "worker_duration_max_to_p50": (
        "distribution.scope_rollups.workers.dimensions.duration_ms.values.max_to_p50"
    ),
    "regional_mean_concurrency": (
        "elapsed_occupancy.scopes.regional.average_live_statement_concurrency"
    ),
}

CANDIDATE_MEASUREMENT_DOMAINS = {
    "end_to_end_ms": "wall_clock",
    "region_to_gac_rows": "dataflow",
    "region_to_gac_payload_bytes": "dataflow",
    "worker_to_region_payload_bytes": "dataflow",
    "repartition_transfer_bytes": "dataflow",
    "max_statement_temp_written_blocks": "materialization",
    "spill_operator_count": "materialization",
    "worker_input_rows_isf": "distribution",
    "worker_duration_max_to_p50": "timing_and_scheduling",
    "regional_mean_concurrency": "timing_and_scheduling",
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build compact state and cohort summaries from a Citracer campaign."
        )
    )
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    campaign = args.campaign.resolve()
    output_dir = (args.output_dir or campaign / "analysis").resolve()
    report = analyze_campaign(campaign, args.panel.resolve(), output_dir)
    print(json.dumps(report["summary"], indent=2, sort_keys=True))
    return 0 if report["summary"]["ready_for_larger_campaign"] else 2


def analyze_campaign(
    campaign: Path, panel_path: Path, output_dir: Path
) -> dict[str, Any]:
    panel = read_object(panel_path)
    panel_results = discover_panel_results(campaign)
    if not panel_results:
        raise FileNotFoundError(f"no panel-result.json found under {campaign / 'captures'}")

    executions = indexed(panel.get("executions"), "execution_id")
    resolved_plan_path = campaign / "resolved-plan.json"
    planned_ids = analysis_execution_ids(panel_results, resolved_plan_path)
    if planned_ids is not None:
        executions = {
            execution_id: execution
            for execution_id, execution in executions.items()
            if execution_id in planned_ids
        }
    comparisons = [
        item
        for item in panel.get("comparisons", [])
        if isinstance(item, Mapping)
        and str(item.get("before_execution_id")) in executions
        and str(item.get("after_execution_id")) in executions
    ]
    captures_by_execution: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for repetition_index, result_path, panel_result in panel_results:
        for run in panel_result.get("runs", []):
            if not isinstance(run, Mapping) or not run.get("execution_id"):
                continue
            execution_id = str(run["execution_id"])
            document_path = resolve_trace_path(run, result_path)
            document = prepare_trace_document(read_object(document_path))
            account = build_execution_account(document, trace_ref=str(document_path))
            captures_by_execution[execution_id].append(
                {
                    "repetition_index": repetition_index,
                    "run": run,
                    "document": document,
                    "document_path": document_path,
                    "account": account,
                }
            )
    result_checks = derive_local_result_checks(comparisons, captures_by_execution)

    output_dir.mkdir(parents=True, exist_ok=True)
    state_rows, measurement_rows = build_state_rows(executions, captures_by_execution)
    write_csv(output_dir / "state-summary.csv", state_rows)
    write_csv(output_dir / "measurement-summary.csv", measurement_rows)
    feature_rows = build_feature_summary_rows(state_rows)
    write_csv(output_dir / "feature-summary.csv", feature_rows)
    write_account_index(output_dir / "account-index.jsonl", state_rows)

    cohort_diffs, diff_rows = build_cohort_diffs(
        comparisons,
        executions,
        captures_by_execution,
        result_checks,
    )
    write_json(output_dir / "cohort-diffs.json", {"comparisons": cohort_diffs})
    write_csv(output_dir / "diff-summary.csv", diff_rows)

    expected_capture_count = len(executions) * len(panel_results)
    observed_capture_count = sum(len(items) for items in captures_by_execution.values())
    complete_capture_count = sum(
        1
        for items in captures_by_execution.values()
        for item in items
        if mapping(item["account"].get("quality")).get("trace_status") == "complete"
    )
    failed_result_checks = sum(
        1
        for checks in result_checks.values()
        for check in checks
        if check.get("status") != "passed"
    )
    eligible_result_check_ids = eligible_comparison_ids_by_repetition(
        panel_results,
        comparisons,
    )
    expected_result_check_count = sum(
        len(comparison_ids) for comparison_ids in eligible_result_check_ids.values()
    )
    observed_result_check_count = sum(len(value) for value in result_checks.values())
    missing_states = sorted(set(executions) - set(captures_by_execution))
    under_repeated_states = sorted(
        execution_id
        for execution_id in executions
        if len(captures_by_execution.get(execution_id, [])) < len(panel_results)
    )
    summary = {
        "campaign": str(campaign),
        "scenario_state_count": len(executions),
        "repetitions_per_state": len(panel_results),
        "expected_capture_count": expected_capture_count,
        "observed_capture_count": observed_capture_count,
        "complete_capture_count": complete_capture_count,
        "comparison_count": len(comparisons),
        "result_comparable_comparison_count": len(
            set().union(*eligible_result_check_ids.values())
            if eligible_result_check_ids
            else set()
        ),
        "expected_result_check_count": expected_result_check_count,
        "result_check_count": observed_result_check_count,
        "failed_result_check_count": failed_result_checks,
        "missing_states": missing_states,
        "under_repeated_states": under_repeated_states,
        "ready_for_larger_campaign": (
            observed_capture_count == expected_capture_count
            and complete_capture_count == expected_capture_count
            and not missing_states
            and not under_repeated_states
            and observed_result_check_count == expected_result_check_count
            and failed_result_checks == 0
        ),
        "interpretation": (
            "Readiness checks capture completeness and result contracts only. "
            "They do not claim runtime stability or freeze an FCM feature vector."
        ),
    }
    report = {
        "schema": "citracer-campaign-analysis",
        "summary": summary,
        "candidate_measurements": CANDIDATE_MEASUREMENTS,
        "candidate_regime_features": {
            feature.feature_id: {
                "label": feature.label,
                "unit": feature.unit,
                "transform": feature.transform,
                "source_metric_ids": list(feature.source_metric_ids),
            }
            for feature in CANDIDATE_REGIME_FEATURES
        },
        "files": {
            "state_summary": "state-summary.csv",
            "measurement_summary": "measurement-summary.csv",
            "feature_summary": "feature-summary.csv",
            "account_index": "account-index.jsonl",
            "cohort_diffs": "cohort-diffs.json",
            "diff_summary": "diff-summary.csv",
        },
    }
    write_json(output_dir / "analysis-summary.json", report)
    return report


def analysis_execution_ids(
    panel_results: Sequence[tuple[int, Path, Mapping[str, Any]]],
    resolved_plan_path: Path,
) -> set[str] | None:
    """Retain prior completed states when a campaign resumes a partial plan."""

    if not resolved_plan_path.is_file():
        return None
    resolved_plan = read_object(resolved_plan_path)
    execution_ids = {
        str(action.get("execution_id"))
        for action in resolved_plan.get("actions", [])
        if isinstance(action, Mapping)
        and action.get("action") == "capture_trace"
        and action.get("execution_id")
    }
    execution_ids.update(
        str(run.get("execution_id"))
        for _, _, panel_result in panel_results
        for run in panel_result.get("runs", [])
        if isinstance(run, Mapping) and run.get("execution_id")
    )
    return execution_ids


def eligible_comparison_ids_by_repetition(
    panel_results: Sequence[tuple[int, Path, Mapping[str, Any]]],
    comparisons: Sequence[Mapping[str, Any]],
) -> dict[int, set[str]]:
    eligible: dict[int, set[str]] = {}
    for repetition_index, _, panel_result in panel_results:
        expectation_status = {
            str(run.get("execution_id")): mapping(
                run.get("expectation_validation")
            ).get("status")
            for run in panel_result.get("runs", [])
            if isinstance(run, Mapping) and run.get("execution_id")
        }
        eligible[repetition_index] = {
            str(comparison.get("comparison_id"))
            for comparison in comparisons
            if expectation_status.get(str(comparison.get("before_execution_id")))
            == "passed"
            and expectation_status.get(str(comparison.get("after_execution_id")))
            == "passed"
        }
    return eligible


def discover_panel_results(
    campaign: Path,
) -> list[tuple[int, Path, Mapping[str, Any]]]:
    captures = campaign / "captures"
    direct = captures / "panel-result.json"
    repetition_paths = sorted(captures.glob("repetition-*/panel-result.json"))
    # A direct result may be left by a targeted validation or repair run. Once
    # explicit repetition directories exist, they define the campaign cohort.
    paths = repetition_paths or ([direct] if direct.is_file() else [])
    result = []
    for fallback_index, path in enumerate(paths, start=1):
        name = path.parent.name
        repetition_index = (
            int(name.rsplit("-", 1)[-1]) if name.startswith("repetition-") else fallback_index
        )
        result.append((repetition_index, path, read_object(path)))
    return result


def derive_local_result_checks(
    comparisons: Sequence[Mapping[str, Any]],
    captures_by_execution: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Compare durable capture result signatures without a live controller run."""
    checks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for comparison in comparisons:
        comparison_id = str(comparison.get("comparison_id") or "")
        before_id = str(comparison.get("before_execution_id") or "")
        after_id = str(comparison.get("after_execution_id") or "")
        expected = mapping(comparison.get("expected_result_contract"))
        expected_status = (
            "equivalent" if expected.get("same_result") is not False else "not_equivalent"
        )
        before_by_repetition = {
            int(item["repetition_index"]): item
            for item in captures_by_execution.get(before_id, [])
        }
        after_by_repetition = {
            int(item["repetition_index"]): item
            for item in captures_by_execution.get(after_id, [])
        }
        for repetition_index in sorted(
            set(before_by_repetition) & set(after_by_repetition)
        ):
            observed = compare_results(
                before_by_repetition[repetition_index]["document"],
                after_by_repetition[repetition_index]["document"],
            )["summary"]
            actual_status = str(observed.get("status") or "not_checked")
            checks[comparison_id].append(
                {
                    "repetition_index": repetition_index,
                    "status": (
                        "passed" if actual_status == expected_status else "failed"
                    ),
                    "actual_result_status": actual_status,
                    "expected_result_status": expected_status,
                    "comparison_status": observed.get("comparison_status"),
                    "source": "local_capture_result_signature",
                }
            )
    return checks


def resolve_trace_path(run: Mapping[str, Any], panel_result_path: Path) -> Path:
    recorded = mapping(run.get("trace_validation")).get("path")
    if recorded:
        candidate = Path(str(recorded)).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        compressed = candidate.with_suffix(candidate.suffix + ".gz")
        if compressed.is_file():
            return compressed.resolve()
    execution_id = str(run.get("execution_id") or "")
    fallback = panel_result_path.parent / "runs" / execution_id / "trace" / "trace-document.json"
    if fallback.is_file():
        return fallback.resolve()
    compressed_fallback = fallback.with_suffix(fallback.suffix + ".gz")
    if compressed_fallback.is_file():
        return compressed_fallback.resolve()
    raise FileNotFoundError(f"trace document is missing for {execution_id}")


def build_state_rows(
    executions: Mapping[str, Mapping[str, Any]],
    captures_by_execution: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = []
    measurement_rows = []
    for execution_id, execution in executions.items():
        captures = sorted(
            captures_by_execution.get(execution_id, []),
            key=lambda item: int(item["repetition_index"]),
        )
        accounts = [mapping(item.get("account")) for item in captures]
        features_by_capture = [
            {
                str(feature["feature_id"]): feature
                for feature in extract_candidate_regime_features(item["document"])
            }
            for item in captures
        ]
        row = {
            "execution_id": execution_id,
            "label": execution.get("label"),
            "logical_question_id": execution.get("logical_question_id"),
            "query_variant_id": execution.get("query_variant_id"),
            "phase": execution.get("phase"),
            "required_state": execution.get("required_state"),
            "repetition_count": len(captures),
            "complete_trace_count": sum(
                mapping(account.get("quality")).get("trace_status") == "complete"
                for account in accounts
            ),
            "mechanisms": "|".join(
                sorted(
                    {
                        str(mechanism)
                        for account in accounts
                        for mechanism in mapping(account.get("morphology")).get(
                            "mechanisms", []
                        )
                    }
                )
            ),
            "semantic_scopes": "|".join(
                sorted(
                    {
                        str(mapping(account.get("morphology")).get("semantic_scope"))
                        for account in accounts
                        if mapping(account.get("morphology")).get("semantic_scope")
                    }
                )
            ),
            "morphology_variant_count": len(
                {
                    (
                        tuple(
                            sorted(
                                str(value)
                                for value in mapping(account.get("morphology")).get(
                                    "mechanisms", []
                                )
                            )
                        ),
                        str(
                            mapping(account.get("morphology")).get("semantic_scope")
                            or ""
                        ),
                    )
                    for account in accounts
                }
            ),
        }
        compact_measurements = {}
        for column, path in CANDIDATE_MEASUREMENTS.items():
            observations = [
                measurement_at(account, path) for account in accounts
            ]
            observations = [item for item in observations if item is not None]
            values = [float(item["value"]) for item in observations if numeric(item.get("value"))]
            summary = numeric_summary(values)
            compact_measurements[column] = {
                **summary,
                "observed": len(values),
                "expected": len(captures),
                "unit": observations[0].get("unit") if observations else None,
            }
            measurement_rows.append(
                {
                    "execution_id": execution_id,
                    "measurement": column,
                    "path": path,
                    "observed": len(values),
                    "expected": len(captures),
                    "unit": observations[0].get("unit") if observations else None,
                    **summary,
                }
            )
        row["candidate_measurements"] = compact_measurements
        compact_features = {}
        for feature in CANDIDATE_REGIME_FEATURES:
            observations = [
                values.get(feature.feature_id, {}) for values in features_by_capture
            ]
            values = [
                float(item["value"])
                for item in observations
                if item.get("availability") == "observed" and numeric(item.get("value"))
            ]
            compact_features[feature.feature_id] = {
                **numeric_summary(values),
                "observed": len(values),
                "expected": len(captures),
                "unit": feature.unit,
                "transform": feature.transform,
                "source_metric_ids": list(feature.source_metric_ids),
            }
        row["candidate_regime_features"] = compact_features
        runtime = compact_measurements["end_to_end_ms"]
        row["runtime_median_ms"] = runtime.get("median")
        row["runtime_minimum_ms"] = runtime.get("minimum")
        row["runtime_maximum_ms"] = runtime.get("maximum")
        rows.append(row)
    return rows, measurement_rows


def build_cohort_diffs(
    comparisons: Sequence[Mapping[str, Any]],
    executions: Mapping[str, Mapping[str, Any]],
    captures_by_execution: Mapping[str, Sequence[Mapping[str, Any]]],
    result_checks: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results = []
    rows = []
    for comparison in comparisons:
        comparison_id = str(comparison.get("comparison_id") or "")
        before_id = str(comparison.get("before_execution_id") or "")
        after_id = str(comparison.get("after_execution_id") or "")
        before_captures = captures_by_execution.get(before_id, [])
        after_captures = captures_by_execution.get(after_id, [])
        if not before_captures or not after_captures:
            continue
        entries = []
        for state_id, captures in (
            (before_id, before_captures),
            (after_id, after_captures),
        ):
            for item in sorted(captures, key=lambda value: int(value["repetition_index"])):
                repetition_index = int(item["repetition_index"])
                entries.append(
                    (
                        item["document"],
                        {
                            "state_id": state_id,
                            "execution_id": f"{state_id}--r{repetition_index:02d}",
                            "trace_ref": str(item["document_path"]),
                            "logical_question_id": comparison.get("logical_question_id"),
                        },
                    )
                )
        manifest = {
            "episode_id": comparison_id,
            "logical_question_id": comparison.get("logical_question_id"),
            "states": [
                {"state_id": before_id, "label": executions.get(before_id, {}).get("label")},
                {"state_id": after_id, "label": executions.get(after_id, {}).get("label")},
            ],
            "transitions": [
                {
                    "from": before_id,
                    "to": after_id,
                    "declared_action": comparison.get("declared_action"),
                }
            ],
        }
        trial = build_trial_diff(
            build_execution_episode(entries, manifest), before_id, after_id
        )
        checks = list(result_checks.get(comparison_id, []))
        unsupported_repetitions = sorted(
            {
                int(capture["repetition_index"])
                for capture in (*before_captures, *after_captures)
                if mapping(mapping(capture.get("run")).get("expectation_validation")).get(
                    "status"
                )
                == "unsupported"
            }
        )
        result_check_status = (
            "not_evaluated_due_to_unsupported_trace_expectation"
            if unsupported_repetitions
            else "passed"
            if checks and all(check.get("status") == "passed" for check in checks)
            else "failed"
            if checks
            else "missing"
        )
        candidate_changes = candidate_changes_from_trial(trial)
        review_summary = mapping(mapping(trial.get("change_review")).get("summary"))
        morphology_review = change_review_by_id(trial).get("morphology.mechanisms", {})
        disjoint_changes = candidate_changes_with_disjoint_ranges(candidate_changes)
        changes_by_domain = candidate_changes_by_domain(candidate_changes)
        before_mechanisms = state_mechanisms(before_captures)
        after_mechanisms = state_mechanisms(after_captures)
        item = {
            "comparison_id": comparison_id,
            "logical_question_id": comparison.get("logical_question_id"),
            "before_execution_id": before_id,
            "after_execution_id": after_id,
            "declared_action": comparison.get("declared_action"),
            "result_checks": checks,
            "result_check_status": result_check_status,
            "unsupported_repetitions": unsupported_repetitions,
            "runtime_change": trial.get("runtime_change"),
            "structural_invariants": trial.get("structural_invariants"),
            "morphology_changed": before_mechanisms != after_mechanisms,
            "morphology": {
                "changed": before_mechanisms != after_mechanisms,
                "before_mechanisms": sorted(before_mechanisms),
                "after_mechanisms": sorted(after_mechanisms),
                "added_mechanisms": sorted(after_mechanisms - before_mechanisms),
                "removed_mechanisms": sorted(before_mechanisms - after_mechanisms),
                "presentation_group": morphology_review.get("presentation_group"),
                "repeat_support": morphology_review.get("repeat_support"),
            },
            "candidate_changes": candidate_changes,
            "change_review_summary": dict(review_summary),
        }
        results.append(item)
        before_runtime = mapping(trial.get("before_state")).get("runtime", {})
        after_runtime = mapping(trial.get("after_state")).get("runtime", {})
        rows.append(
            {
                "comparison_id": comparison_id,
                "logical_question_id": comparison.get("logical_question_id"),
                "before_execution_id": before_id,
                "after_execution_id": after_id,
                "before_repetitions": before_runtime.get("observed_runtime_count"),
                "after_repetitions": after_runtime.get("observed_runtime_count"),
                "before_runtime_median_ms": before_runtime.get("median_ms"),
                "after_runtime_median_ms": after_runtime.get("median_ms"),
                "runtime_ranges_overlap": mapping(
                    trial.get("runtime_change")
                ).get("observed_range_overlap", {}).get("overlaps"),
                "result_checks_passed": sum(
                    check.get("status") == "passed" for check in checks
                ),
                "result_checks_total": len(checks),
                "result_check_status": result_check_status,
                "morphology_changed": before_mechanisms != after_mechanisms,
                "added_mechanisms": "|".join(
                    sorted(after_mechanisms - before_mechanisms)
                ),
                "removed_mechanisms": "|".join(
                    sorted(before_mechanisms - after_mechanisms)
                ),
                "candidate_measurements_changed": len(candidate_changes),
                "repeat_supported_physical_changes": review_summary.get(
                    "repeat_supported_physical_changes_count", 0
                ),
                "physical_changes_with_observed_variation": review_summary.get(
                    "physical_changes_with_observed_variation_count", 0
                ),
                "timing_and_scheduling_context_changes": review_summary.get(
                    "timing_and_scheduling_context_count", 0
                ),
                "availability_and_comparability_changes": review_summary.get(
                    "availability_and_comparability_count", 0
                ),
                "candidate_changes_with_disjoint_ranges": len(disjoint_changes),
                "disjoint_changed_candidates": "|".join(
                    str(change["measurement"]) for change in disjoint_changes
                ),
                "changed_candidates": "|".join(
                    str(change["measurement"]) for change in candidate_changes
                ),
                "changed_domains": "|".join(
                    domain for domain, changes in changes_by_domain.items() if changes
                ),
                **{
                    f"{domain}_changes": "|".join(
                        str(change["measurement"]) for change in changes
                    )
                    for domain, changes in changes_by_domain.items()
                },
            }
        )
    return results, rows


def candidate_changes_from_trial(trial: Mapping[str, Any]) -> list[dict[str, Any]]:
    names_by_path = {path: name for name, path in CANDIDATE_MEASUREMENTS.items()}
    review = change_review_by_id(trial)
    rows = mapping(trial.get("account_change")).get("measurements", [])
    result = []
    for item in rows:
        if not isinstance(item, Mapping) or item.get("path") not in names_by_path:
            continue
        status = str(item.get("status") or "")
        change_kind = item.get("change_kind")
        if status == "only_before":
            change_kind = "measurement_not_observed_after"
        elif status == "only_after":
            change_kind = "measurement_not_observed_before"
        elif change_kind in (None, "unchanged"):
            continue
        result.append(
            {
                "measurement": names_by_path[str(item.get("path"))],
                "path": item.get("path"),
                "status": status,
                "change_kind": change_kind,
                "before_median": item.get("before_median"),
                "after_median": item.get("after_median"),
                "before_observed_summary": item.get("before_observed_summary"),
                "after_observed_summary": item.get("after_observed_summary"),
                "observed_range_overlap": item.get("observed_range_overlap"),
                "measurement_definition": item.get("measurement_definition"),
                "physical_domain": mapping(review.get(str(item.get("path")))).get(
                    "physical_domain"
                ),
                "presentation_group": mapping(
                    review.get(str(item.get("path")))
                ).get("presentation_group"),
                "repeat_support": mapping(review.get(str(item.get("path")))).get(
                    "repeat_support"
                ),
            }
        )
    order = {name: index for index, name in enumerate(CANDIDATE_MEASUREMENTS)}
    return sorted(result, key=lambda item: order[str(item["measurement"])])


def change_review_by_id(trial: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    result = {}
    groups = mapping(trial.get("change_review")).get("groups", [])
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        for change in group.get("changes", []):
            if isinstance(change, Mapping) and change.get("change_id"):
                result[str(change["change_id"])] = change
    return result


def candidate_changes_by_domain(
    changes: Sequence[Mapping[str, Any]],
) -> dict[str, list[Mapping[str, Any]]]:
    grouped = {
        domain: []
        for domain in (
            "wall_clock",
            "dataflow",
            "materialization",
            "distribution",
            "timing_and_scheduling",
        )
    }
    for change in changes:
        measurement = str(change.get("measurement") or "")
        domain = CANDIDATE_MEASUREMENT_DOMAINS.get(measurement)
        if domain is not None:
            grouped[domain].append(change)
    return grouped


def candidate_changes_with_disjoint_ranges(
    changes: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    return [
        change
        for change in changes
        if bool(mapping(change.get("observed_range_overlap")))
        and mapping(change.get("observed_range_overlap")).get("overlaps") is False
    ]


def state_mechanisms(captures: Sequence[Mapping[str, Any]]) -> set[str]:
    return {
        str(mechanism)
        for capture in captures
        for mechanism in mapping(
            mapping(capture.get("account")).get("morphology")
        ).get("mechanisms", [])
    }


def measurement_at(account: Mapping[str, Any], path: str) -> Mapping[str, Any] | None:
    return stable_account_measurements(account).get(path)


def numeric_summary(values: Sequence[float]) -> dict[str, float]:
    if not values:
        return {}
    center = float(median(values))
    return {
        "median": center,
        "minimum": min(values),
        "maximum": max(values),
        "mad": float(median([abs(value - center) for value in values])),
    }


def relative_span(minimum: float, maximum: float, center: float) -> float:
    if center == 0:
        return maximum - minimum
    return (maximum - minimum) / abs(center)


def build_feature_summary_rows(
    state_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    for feature in CANDIDATE_REGIME_FEATURES:
        trace_observed = 0
        trace_expected = 0
        complete_states = 0
        spans = []
        for state in state_rows:
            summary = mapping(state.get("candidate_regime_features")).get(
                feature.feature_id, {}
            )
            observed = int(summary.get("observed") or 0)
            expected = int(summary.get("expected") or 0)
            trace_observed += observed
            trace_expected += expected
            if expected == 0 or observed != expected:
                continue
            complete_states += 1
            if all(numeric(summary.get(key)) for key in ("minimum", "maximum", "median")):
                spans.append(
                    relative_span(
                        float(summary["minimum"]),
                        float(summary["maximum"]),
                        float(summary["median"]),
                    )
                )
        rows.append(
            {
                "feature": feature.feature_id,
                "unit": feature.unit,
                "transform": feature.transform,
                "trace_observed": trace_observed,
                "trace_expected": trace_expected,
                "trace_coverage": (
                    trace_observed / trace_expected if trace_expected else None
                ),
                "complete_states": complete_states,
                "state_count": len(state_rows),
                "state_coverage": (
                    complete_states / len(state_rows) if state_rows else None
                ),
                "states_with_span": len(spans),
                "median_within_state_relative_span": (
                    float(median(spans)) if spans else None
                ),
                "max_within_state_relative_span": max(spans) if spans else None,
            }
        )
    return rows


def write_account_index(path: Path, state_rows: Sequence[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in state_rows:
            compact = {
                key: row.get(key)
                for key in (
                    "execution_id",
                    "label",
                    "logical_question_id",
                    "query_variant_id",
                    "phase",
                    "required_state",
                    "repetition_count",
                    "complete_trace_count",
                    "mechanisms",
                    "semantic_scopes",
                    "candidate_measurements",
                    "candidate_regime_features",
                )
            }
            handle.write(json.dumps(compact, sort_keys=True) + "\n")


def write_csv(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    serializable = [
        {
            key: value
            for key, value in row.items()
            if key not in {"candidate_measurements", "candidate_regime_features"}
        }
        for row in rows
    ]
    if not serializable:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(serializable[0])
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(serializable)


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_object(path: Path) -> Mapping[str, Any]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            value = json.load(handle)
    else:
        value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"expected a JSON object in {path}")
    return value


def indexed(values: Any, key: str) -> dict[str, Mapping[str, Any]]:
    return {
        str(item[key]): item
        for item in values or []
        if isinstance(item, Mapping) and item.get(key)
    }


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def numeric(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


if __name__ == "__main__":
    raise SystemExit(main())
