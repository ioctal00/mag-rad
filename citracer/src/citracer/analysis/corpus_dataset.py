from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any


REPETITION_PATTERN = re.compile(r"^repetition-(\d+)$")


def collect_capture_rows(
    campaigns: Sequence[Path], output_dir: Path
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    capture_ids: set[str] = set()
    run_ids: set[str] = set()
    for campaign in sorted(path.resolve() for path in campaigns):
        campaign_id = campaign.name
        panel_paths = sorted(campaign.glob("captures/repetition-*/panel-result.json"))
        for panel_path in panel_paths:
            match = REPETITION_PATTERN.match(panel_path.parent.name)
            if match is None:
                raise ValueError(f"invalid repetition directory: {panel_path.parent}")
            repetition = int(match.group(1))
            panel = read_object(panel_path)
            for run in panel.get("runs", []):
                if not isinstance(run, Mapping):
                    continue
                execution_id = required_text(run, "execution_id", panel_path)
                run_id = required_text(run, "run_id", panel_path)
                state_id = f"{campaign_id}:{execution_id}"
                capture_id = f"{state_id}:r{repetition:02d}"
                if capture_id in capture_ids:
                    raise ValueError(f"duplicate capture identifier: {capture_id}")
                if run_id in run_ids:
                    raise ValueError(f"duplicate run identifier: {run_id}")
                capture_ids.add(capture_id)
                run_ids.add(run_id)

                execution = as_mapping(run.get("execution"))
                trace = as_mapping(run.get("trace_validation"))
                validation = as_mapping(trace.get("validation"))
                expectation = as_mapping(run.get("expectation_validation"))
                recorded_trace_path = optional_path(trace.get("path"))
                trace_path = retained_trace_path(recorded_trace_path)
                sql_path = optional_path(run.get("sql_path"))
                eligibility_reasons = capture_eligibility_reasons(
                    run, execution, trace, validation, trace_path
                )
                rows.append(
                    {
                        "capture_id": capture_id,
                        "state_id": state_id,
                        "campaign_id": campaign_id,
                        "execution_id": execution_id,
                        "repetition": repetition,
                        "run_id": run_id,
                        "dataset_snapshot_id": run.get("dataset_snapshot_id"),
                        "run_status": run.get("status"),
                        "evidence_status": run.get("evidence_status"),
                        "execution_status": execution.get("status"),
                        "timed_out": boolean_cell(execution.get("timed_out")),
                        "duration_ms": execution.get("duration_ms"),
                        "started_at_unix": execution.get("started_at_unix"),
                        "finished_at_unix": execution.get("finished_at_unix"),
                        "result_sha256": execution.get("result_sha256"),
                        "result_row_count": execution.get("result_row_count"),
                        "result_size_bytes": execution.get("result_size_bytes"),
                        "result_semantics": execution.get("result_semantics"),
                        "result_verification_strength": execution.get(
                            "verification_strength"
                        ),
                        "column_type_signature": execution.get(
                            "column_type_signature"
                        ),
                        "expectation_status": expectation.get("status"),
                        "trace_validation_status": trace.get("status"),
                        "trace_complete": boolean_cell(validation.get("complete")),
                        "trace_valid": boolean_cell(validation.get("valid")),
                        "trace_issue_count": validation.get("issue_count"),
                        "trace_document_id": trace.get("document_id"),
                        "trace_schema_version": trace.get("schema_version"),
                        "trace_sha256": trace.get("sha256"),
                        "trace_size_bytes": trace.get("size_bytes"),
                        "trace_document_ref": relative_ref(trace_path, output_dir),
                        "trace_storage": (
                            "gzip" if trace_path and trace_path.suffix == ".gz" else "plain"
                        ),
                        "trace_document_present": boolean_cell(
                            trace_path is not None and trace_path.is_file()
                        ),
                        "sql_source_ref": relative_ref(sql_path, output_dir),
                        "sql_sha256": file_sha256(sql_path),
                        "session_settings_json": compact_json(
                            run.get("session_settings") or {}
                        ),
                        "warnings_json": compact_json(run.get("warnings") or []),
                        "distributed_trace_eligible": boolean_cell(
                            not eligibility_reasons
                        ),
                        "eligibility_reasons": "|".join(eligibility_reasons),
                    }
                )
    return sorted(
        rows,
        key=lambda row: (
            str(row["campaign_id"]),
            str(row["execution_id"]),
            int(row["repetition"]),
        ),
    )


def build_state_feature_rows(
    states: Sequence[Mapping[str, Any]], feature_contract: Mapping[str, Any]
) -> list[dict[str, Any]]:
    rows = []
    for state in states:
        summaries = as_mapping(state.get("candidate_regime_features"))
        for feature_id, raw_contract in feature_contract.items():
            contract = as_mapping(raw_contract)
            summary = as_mapping(summaries.get(feature_id))
            observed = integer(summary.get("observed"))
            expected = integer(summary.get("expected"))
            availability = availability_status(observed, expected)
            rows.append(
                {
                    **state_identity(state),
                    "feature_id": feature_id,
                    "label": contract.get("label"),
                    "unit": contract.get("unit"),
                    "transform": contract.get("transform"),
                    "source_metric_ids": "|".join(
                        str(value)
                        for value in contract.get("source_metric_ids", [])
                    ),
                    "availability": availability,
                    "observed": observed,
                    "expected": expected,
                    "median": summary.get("median"),
                    "mad": summary.get("mad"),
                    "minimum": summary.get("minimum"),
                    "maximum": summary.get("maximum"),
                    "relative_span": relative_span(summary),
                }
            )
    return rows


def build_state_feature_matrix_rows(
    states: Sequence[Mapping[str, Any]], feature_contract: Mapping[str, Any]
) -> list[dict[str, Any]]:
    rows = []
    feature_ids = list(feature_contract)
    for state in states:
        summaries = as_mapping(state.get("candidate_regime_features"))
        complete = []
        missing = []
        row = state_identity(state)
        for feature_id in feature_ids:
            summary = as_mapping(summaries.get(feature_id))
            observed = integer(summary.get("observed"))
            expected = integer(summary.get("expected"))
            if availability_status(observed, expected) == "complete":
                complete.append(feature_id)
                row[feature_id] = summary.get("median")
            else:
                missing.append(feature_id)
                row[feature_id] = None
        row.update(
            {
                "complete_feature_count": len(complete),
                "candidate_feature_count": len(feature_ids),
                "complete_candidate_vector": boolean_cell(not missing),
                "missing_feature_ids": "|".join(missing),
            }
        )
        rows.append(row)
    return rows


def build_state_eligibility_rows(
    state_rows: Sequence[Mapping[str, Any]],
    account_rows: Sequence[Mapping[str, Any]],
    capture_rows: Sequence[Mapping[str, Any]],
    comparisons: Sequence[Mapping[str, Any]],
    feature_contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    state_summary = {str(row.get("state_id")): row for row in state_rows}
    captures_by_state: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in capture_rows:
        captures_by_state[str(row.get("state_id"))].append(row)
    comparisons_by_state: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for comparison in comparisons:
        for key in ("before_state_id", "after_state_id"):
            state_id = str(comparison.get(key) or "")
            if state_id:
                comparisons_by_state[state_id].append(comparison)

    rows = []
    feature_ids = list(feature_contract)
    for account in account_rows:
        state_id = str(account.get("state_id"))
        state = state_summary.get(state_id, {})
        captures = captures_by_state.get(state_id, [])
        expected = integer(
            account.get("repetition_count") or state.get("repetition_count")
        )
        complete_capture_count = sum(
            truthy(row.get("distributed_trace_eligible")) for row in captures
        )
        snapshot_variants = distinct_count(
            row.get("dataset_snapshot_id") for row in captures
        )
        result_variants = distinct_count(row.get("result_sha256") for row in captures)
        type_variants = distinct_count(
            row.get("column_type_signature") for row in captures
        )
        account_reasons = []
        if len(captures) != expected:
            account_reasons.append("capture_count_mismatch")
        if complete_capture_count != expected:
            account_reasons.append("incomplete_distributed_trace")
        if snapshot_variants != 1:
            account_reasons.append("dataset_snapshot_changed")
        morphology_stable = str(state.get("morphology_variant_count") or "0") == "1"
        if not morphology_stable:
            account_reasons.append("morphology_varied_within_state")

        summaries = as_mapping(account.get("candidate_regime_features"))
        missing_features = []
        for feature_id in feature_ids:
            summary = as_mapping(summaries.get(feature_id))
            if availability_status(
                integer(summary.get("observed")), integer(summary.get("expected"))
            ) != "complete":
                missing_features.append(feature_id)
        regime_reasons = list(account_reasons)
        if missing_features:
            regime_reasons.append("missing_candidate_features")

        declared = comparisons_by_state.get(state_id, [])
        validated = sum(
            item.get("result_check_status") == "passed" for item in declared
        )
        rows.append(
            {
                **state_identity(account),
                "capture_count": len(captures),
                "expected_capture_count": expected,
                "distributed_trace_eligible_capture_count": complete_capture_count,
                "dataset_snapshot_variant_count": snapshot_variants,
                "result_hash_variant_count": result_variants,
                "exact_result_repeat_stable": boolean_cell(result_variants == 1),
                "column_type_signature_variant_count": type_variants,
                "morphology_stable": boolean_cell(morphology_stable),
                "state_account_available": 1,
                "distributed_account_eligible": boolean_cell(not account_reasons),
                "distributed_account_exclusion_reasons": "|".join(account_reasons),
                "complete_candidate_feature_count": len(feature_ids)
                - len(missing_features),
                "candidate_feature_count": len(feature_ids),
                "regime_complete_case_eligible": boolean_cell(not regime_reasons),
                "regime_exclusion_reasons": "|".join(regime_reasons),
                "missing_candidate_feature_ids": "|".join(missing_features),
                "declared_comparison_count": len(declared),
                "result_checked_comparison_count": validated,
                "all_declared_comparisons_result_checked": boolean_cell(
                    not declared or validated == len(declared)
                ),
            }
        )
    return rows


def dataset_quality_summary(
    capture_rows: Sequence[Mapping[str, Any]],
    eligibility_rows: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    return {
        "retained_capture_count": len(capture_rows),
        "distributed_trace_eligible_capture_count": sum(
            truthy(row.get("distributed_trace_eligible")) for row in capture_rows
        ),
        "state_count": len(eligibility_rows),
        "state_account_available_count": sum(
            truthy(row.get("state_account_available")) for row in eligibility_rows
        ),
        "distributed_account_eligible_state_count": sum(
            truthy(row.get("distributed_account_eligible"))
            for row in eligibility_rows
        ),
        "regime_complete_case_eligible_state_count": sum(
            truthy(row.get("regime_complete_case_eligible"))
            for row in eligibility_rows
        ),
        "exact_result_repeat_stable_state_count": sum(
            truthy(row.get("exact_result_repeat_stable"))
            for row in eligibility_rows
        ),
    }


def file_record(path: Path, *, row_count: int | None = None) -> dict[str, Any]:
    record = {
        "path": path.name,
        "sha256": file_sha256(path),
        "size_bytes": path.stat().st_size,
    }
    if row_count is not None:
        record["row_count"] = row_count
    return record


def dataset_id(
    source_records: Sequence[Mapping[str, Any]],
    files: Sequence[Mapping[str, Any]],
) -> str:
    identity = {
        "schema": "citracer-analysis-dataset",
        "sources": [
            {
                "campaign_id": item.get("campaign_id"),
                "analysis_summary_sha256": item.get("analysis_summary_sha256"),
            }
            for item in source_records
        ],
        "files": [
            {"path": item.get("path"), "sha256": item.get("sha256")}
            for item in files
        ],
    }
    return hashlib.sha256(compact_json(identity).encode("utf-8")).hexdigest()


def source_campaign_records(campaigns: Sequence[Path]) -> list[dict[str, Any]]:
    rows = []
    for campaign in sorted(path.resolve() for path in campaigns):
        summary = campaign / "analysis" / "analysis-summary.json"
        rows.append(
            {
                "campaign_id": campaign.name,
                "campaign_ref": str(campaign),
                "analysis_summary_sha256": file_sha256(summary),
            }
        )
    return rows


def audit_analysis_dataset(dataset: Path) -> dict[str, Any]:
    dataset = dataset.resolve()
    manifest = read_object(dataset / "dataset-manifest.json")
    issues: list[dict[str, str]] = []
    file_records = manifest.get("files", [])
    if not isinstance(file_records, list):
        raise ValueError("dataset manifest files must be an array")
    for raw_record in file_records:
        record = as_mapping(raw_record)
        path = dataset / str(record.get("path") or "")
        if not path.is_file():
            issues.append(issue("file_missing", str(path)))
            continue
        actual_sha = file_sha256(path)
        if actual_sha != record.get("sha256"):
            issues.append(issue("checksum_mismatch", path.name))
        expected_rows = record.get("row_count")
        if isinstance(expected_rows, int):
            actual_rows = tabular_row_count(path)
            if actual_rows != expected_rows:
                issues.append(
                    issue(
                        "row_count_mismatch",
                        f"{path.name}: {actual_rows} != {expected_rows}",
                    )
                )
    expected_id = dataset_id(
        [as_mapping(item) for item in manifest.get("sources", [])],
        [as_mapping(item) for item in file_records],
    )
    if manifest.get("dataset_id") != expected_id:
        issues.append(issue("dataset_id_mismatch", "manifest identity is stale"))

    states = read_csv_rows(dataset / "corpus-state-summary.csv")
    captures = read_csv_rows(dataset / "corpus-captures.csv")
    eligibility = read_csv_rows(dataset / "corpus-state-eligibility.csv")
    features = read_csv_rows(dataset / "corpus-state-features.csv")
    matrix = read_csv_rows(dataset / "corpus-state-feature-matrix.csv")
    state_ids = [str(row.get("state_id")) for row in states]
    capture_ids = [str(row.get("capture_id")) for row in captures]
    if len(state_ids) != len(set(state_ids)):
        issues.append(issue("duplicate_state_id", "state identifiers are not unique"))
    if len(capture_ids) != len(set(capture_ids)):
        issues.append(issue("duplicate_capture_id", "capture identifiers are not unique"))
    unknown_capture_states = sorted(
        {str(row.get("state_id")) for row in captures} - set(state_ids)
    )
    if unknown_capture_states:
        issues.append(
            issue(
                "unknown_capture_state",
                "|".join(unknown_capture_states[:10]),
            )
        )
    if {str(row.get("state_id")) for row in eligibility} != set(state_ids):
        issues.append(issue("eligibility_state_mismatch", "eligibility coverage differs"))
    if {str(row.get("state_id")) for row in matrix} != set(state_ids):
        issues.append(issue("feature_matrix_state_mismatch", "matrix coverage differs"))

    missing_trace_refs = []
    for row in captures:
        trace_ref = str(row.get("trace_document_ref") or "")
        if not trace_ref or not (dataset / trace_ref).resolve().is_file():
            missing_trace_refs.append(str(row.get("capture_id")))
    if missing_trace_refs:
        issues.append(
            issue("trace_reference_missing", "|".join(missing_trace_refs[:10]))
        )

    for row in features:
        for field in ("median", "mad", "minimum", "maximum", "relative_span"):
            raw_value = row.get(field)
            if raw_value in (None, ""):
                continue
            try:
                value = float(str(raw_value))
            except ValueError:
                issues.append(
                    issue(
                        "invalid_numeric_feature",
                        f"{row.get('state_id')}:{row.get('feature_id')}:{field}",
                    )
                )
                continue
            if not math.isfinite(value):
                issues.append(
                    issue(
                        "non_finite_feature",
                        f"{row.get('state_id')}:{row.get('feature_id')}:{field}",
                    )
                )

    expected_quality = as_mapping(manifest.get("quality"))
    actual_quality = {
        "retained_capture_count": len(captures),
        "distributed_trace_eligible_capture_count": sum(
            truthy(row.get("distributed_trace_eligible")) for row in captures
        ),
        "state_count": len(states),
        "state_account_available_count": sum(
            truthy(row.get("state_account_available")) for row in eligibility
        ),
        "distributed_account_eligible_state_count": sum(
            truthy(row.get("distributed_account_eligible")) for row in eligibility
        ),
        "regime_complete_case_eligible_state_count": sum(
            truthy(row.get("regime_complete_case_eligible")) for row in eligibility
        ),
        "exact_result_repeat_stable_state_count": sum(
            truthy(row.get("exact_result_repeat_stable")) for row in eligibility
        ),
    }
    if dict(expected_quality) != actual_quality:
        issues.append(issue("quality_summary_mismatch", "manifest counts are stale"))

    return {
        "schema": "citracer-analysis-dataset-audit",
        "dataset_id": manifest.get("dataset_id"),
        "valid": not issues,
        "issue_count": len(issues),
        "issues": issues,
        "quality": actual_quality,
        "state_feature_row_count": len(features),
        "trace_reference_count": len(captures),
        "trace_rehash_policy": (
            "Recorded canonical trace checksums are preserved in corpus-captures.csv; "
            "the audit verifies retained artifact references without decompressing and "
            "rehashing every raw trace."
        ),
    }


def capture_eligibility_reasons(
    run: Mapping[str, Any],
    execution: Mapping[str, Any],
    trace: Mapping[str, Any],
    validation: Mapping[str, Any],
    trace_path: Path | None,
) -> list[str]:
    reasons = []
    if run.get("status") != "complete":
        reasons.append("run_not_complete")
    if execution.get("status") != "complete":
        reasons.append("execution_not_complete")
    if truthy(execution.get("timed_out")):
        reasons.append("execution_timed_out")
    if run.get("evidence_status") != "complete":
        reasons.append("evidence_not_complete")
    if trace.get("status") != "passed":
        reasons.append("trace_validation_failed")
    if not truthy(validation.get("valid")):
        reasons.append("trace_document_invalid")
    if not truthy(validation.get("complete")):
        reasons.append("trace_document_incomplete")
    if trace_path is None or not trace_path.is_file():
        reasons.append("trace_document_missing")
    if not trace.get("sha256"):
        reasons.append("trace_checksum_missing")
    return reasons


def state_identity(state: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "state_id": state.get("state_id"),
        "campaign_id": state.get("campaign_id"),
        "execution_id": state.get("execution_id"),
        "logical_question_id": state.get("logical_question_id"),
        "query_variant_id": state.get("query_variant_id"),
        "required_state": state.get("required_state"),
        "phase": state.get("phase"),
        "mechanisms": state.get("mechanisms"),
        "semantic_scopes": state.get("semantic_scopes"),
    }


def relative_span(summary: Mapping[str, Any]) -> float | None:
    values = [summary.get(key) for key in ("minimum", "maximum", "median")]
    if not all(isinstance(value, (int, float)) for value in values):
        return None
    minimum, maximum, center = (float(value) for value in values)
    return maximum - minimum if center == 0 else (maximum - minimum) / abs(center)


def availability_status(observed: int, expected: int) -> str:
    if expected <= 0 or observed <= 0:
        return "unavailable"
    if observed == expected:
        return "complete"
    return "partial"


def required_text(value: Mapping[str, Any], key: str, source: Path) -> str:
    result = str(value.get(key) or "")
    if not result:
        raise ValueError(f"{key} is missing in {source}")
    return result


def optional_path(value: Any) -> Path | None:
    return Path(str(value)).resolve() if value else None


def retained_trace_path(recorded_path: Path | None) -> Path | None:
    if recorded_path is None or recorded_path.is_file():
        return recorded_path
    compressed = recorded_path.with_suffix(recorded_path.suffix + ".gz")
    return compressed if compressed.is_file() else recorded_path


def relative_ref(path: Path | None, output_dir: Path) -> str | None:
    if path is None:
        return None
    return os.path.relpath(path, output_dir.resolve())


def file_sha256(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def tabular_row_count(path: Path) -> int:
    if path.suffix == ".csv":
        return len(read_csv_rows(path))
    if path.suffix == ".jsonl":
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line)
    raise ValueError(f"row count is unsupported for {path}")


def issue(code: str, detail: str) -> dict[str, str]:
    return {"code": code, "detail": detail}


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def read_object(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"expected JSON object in {path}")
    return value


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def integer(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def boolean_cell(value: Any) -> int:
    return int(truthy(value))


def distinct_count(values: Iterable[Any]) -> int:
    return len({value for value in values if value not in (None, "")})
