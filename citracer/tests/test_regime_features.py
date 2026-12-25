from __future__ import annotations

from typing import Any

from citracer.analysis.regime_features import extract_candidate_regime_features


def metric(
    metric_id: str,
    value: float | None,
    availability: str = "observed",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "metric_id": metric_id,
        "value": value,
        "availability": availability,
        **extra,
    }


def document(
    *,
    repartition_metric: dict[str, Any] | None = None,
    block_size: int | None = 8192,
) -> dict[str, Any]:
    values = [
        metric("region_to_gac_rows", 20),
        metric("region_to_gac_payload_bytes", 2000),
        metric("regional_input_rows", 99),
        metric("gac_fanin_to_final_rows_ratio", 4),
        metric("fdw_observed_interval_union_over_root", 0.5),
        metric("regional_time_cv", 0.25),
        metric("task_scan_rows_isf_normalized", 0.1),
        metric("statement_temp_written_blocks_max", 2),
        repartition_metric
        or metric(
            "repartition_stage_count",
            None,
            "not_applicable",
            reason_code="no_repartition_stage",
        ),
    ]
    return {
        "canonical_snapshot": {"metrics": {"values": values}},
        "diagnostic_metrics": {
            "spill_intensity": {"block_size_bytes": block_size}
        },
    }


def index_features(value: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["feature_id"]: item for item in value}


def test_extracts_provisional_features_without_imputation():
    features = index_features(extract_candidate_regime_features(document()))

    assert len(features) == 8
    assert features["region_to_gac_row_fraction"]["value"] == 0.2
    assert features["region_to_gac_payload_bytes_per_input_row"]["value"] == 20
    assert features["peak_temp_bytes_per_input_row"]["value"] == 163.84
    assert features["repartition_present"]["value"] == 0


def test_repartition_presence_requires_observed_absence_or_count():
    observed = document(repartition_metric=metric("repartition_stage_count", 2))
    missing = document(
        repartition_metric=metric(
            "repartition_stage_count", None, "missing", reason_code="hook_event_missing"
        )
    )

    observed_features = index_features(extract_candidate_regime_features(observed))
    missing_features = index_features(extract_candidate_regime_features(missing))

    assert observed_features["repartition_present"]["value"] == 1
    assert missing_features["repartition_present"]["value"] is None
    assert missing_features["repartition_present"]["availability"] == "unavailable"


def test_nonzero_temp_blocks_require_captured_block_size():
    features = index_features(
        extract_candidate_regime_features(document(block_size=None))
    )

    assert features["peak_temp_bytes_per_input_row"]["value"] is None
    assert features["peak_temp_bytes_per_input_row"]["availability"] == "unavailable"


def test_zero_temp_blocks_do_not_require_block_size():
    value = document(block_size=None)
    next(
        item
        for item in value["canonical_snapshot"]["metrics"]["values"]
        if item["metric_id"] == "statement_temp_written_blocks_max"
    )["value"] = 0

    features = index_features(extract_candidate_regime_features(value))

    assert features["peak_temp_bytes_per_input_row"]["value"] == 0
