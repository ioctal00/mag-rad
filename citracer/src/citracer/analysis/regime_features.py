from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from citracer.core.model import TraceContractError


@dataclass(frozen=True)
class CandidateRegimeFeature:
    feature_id: str
    label: str
    unit: str
    transform: str
    source_metric_ids: tuple[str, ...]
    extractor: Callable[[Mapping[str, Mapping[str, Any]], Mapping[str, Any]], float | None]


def _observed_metric(
    metrics: Mapping[str, Mapping[str, Any]], metric_id: str
) -> float | None:
    metric = metrics.get(metric_id, {})
    value = metric.get("value")
    if (
        metric.get("availability") == "observed"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    ):
        return float(value)
    return None


def _ratio(
    metrics: Mapping[str, Mapping[str, Any]],
    _document: Mapping[str, Any],
    numerator: str,
    denominator: str,
) -> float | None:
    left = _observed_metric(metrics, numerator)
    right = _observed_metric(metrics, denominator)
    if left is None or right is None:
        return None
    return left / (right + 1.0)


def _metric(
    metrics: Mapping[str, Mapping[str, Any]],
    _document: Mapping[str, Any],
    metric_id: str,
) -> float | None:
    return _observed_metric(metrics, metric_id)


def _peak_temp_bytes_per_input_row(
    metrics: Mapping[str, Mapping[str, Any]], document: Mapping[str, Any]
) -> float | None:
    blocks = _observed_metric(metrics, "statement_temp_written_blocks_max")
    input_rows = _observed_metric(metrics, "regional_input_rows")
    if blocks is None or input_rows is None:
        return None
    if blocks == 0:
        return 0.0
    diagnostic = document.get("diagnostic_metrics")
    spill = diagnostic.get("spill_intensity", {}) if isinstance(diagnostic, Mapping) else {}
    block_size = spill.get("block_size_bytes") if isinstance(spill, Mapping) else None
    if (
        not isinstance(block_size, (int, float))
        or isinstance(block_size, bool)
        or not math.isfinite(float(block_size))
        or block_size <= 0
    ):
        return None
    return blocks * float(block_size) / (input_rows + 1.0)


def _repartition_present(
    metrics: Mapping[str, Mapping[str, Any]], _document: Mapping[str, Any]
) -> float | None:
    count = _observed_metric(metrics, "repartition_stage_count")
    if count is not None:
        return float(count > 0)
    metric = metrics.get("repartition_stage_count", {})
    if (
        metric.get("availability") == "not_applicable"
        and metric.get("reason_code") == "no_repartition_stage"
    ):
        return 0.0
    return None


# This list is deliberately provisional. It supports corpus design and availability
# audits; it is not a frozen FCM model or a claim that every coordinate will survive.
CANDIDATE_REGIME_FEATURES = (
    CandidateRegimeFeature(
        "region_to_gac_row_fraction",
        "Region-to-GAC rows per regional input row",
        "ratio",
        "log1p",
        ("region_to_gac_rows", "regional_input_rows"),
        lambda metrics, document: _ratio(
            metrics, document, "region_to_gac_rows", "regional_input_rows"
        ),
    ),
    CandidateRegimeFeature(
        "region_to_gac_payload_bytes_per_input_row",
        "Region-to-GAC payload bytes per regional input row",
        "bytes_per_row",
        "log1p",
        ("region_to_gac_payload_bytes", "regional_input_rows"),
        lambda metrics, document: _ratio(
            metrics, document, "region_to_gac_payload_bytes", "regional_input_rows"
        ),
    ),
    CandidateRegimeFeature(
        "gac_fanin_to_final_rows_ratio",
        "GAC fan-in rows per final row",
        "rows_per_row",
        "log1p",
        ("gac_fanin_to_final_rows_ratio",),
        lambda metrics, document: _metric(
            metrics, document, "gac_fanin_to_final_rows_ratio"
        ),
    ),
    CandidateRegimeFeature(
        "regional_occupied_share",
        "Observed regional interval union over query runtime",
        "ratio",
        "identity",
        ("fdw_observed_interval_union_over_root",),
        lambda metrics, document: _metric(
            metrics, document, "fdw_observed_interval_union_over_root"
        ),
    ),
    CandidateRegimeFeature(
        "regional_time_cv",
        "Regional execution-time variation",
        "coefficient_of_variation",
        "log1p",
        ("regional_time_cv",),
        lambda metrics, document: _metric(metrics, document, "regional_time_cv"),
    ),
    CandidateRegimeFeature(
        "task_scan_rows_isf_normalized",
        "Normalized task scan-row imbalance",
        "normalized_ratio",
        "identity",
        ("task_scan_rows_isf_normalized",),
        lambda metrics, document: _metric(
            metrics, document, "task_scan_rows_isf_normalized"
        ),
    ),
    CandidateRegimeFeature(
        "peak_temp_bytes_per_input_row",
        "Peak statement temp bytes per regional input row",
        "bytes_per_row",
        "log1p",
        ("statement_temp_written_blocks_max", "regional_input_rows"),
        _peak_temp_bytes_per_input_row,
    ),
    CandidateRegimeFeature(
        "repartition_present",
        "Repartition mechanism present",
        "boolean",
        "identity",
        ("repartition_stage_count",),
        _repartition_present,
    ),
)


def extract_candidate_regime_features(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract the provisional regime coordinates without imputing missing evidence."""
    snapshot = document.get("canonical_snapshot")
    if not isinstance(snapshot, Mapping):
        raise TraceContractError("candidate regime features require a canonical snapshot")
    metric_container = snapshot.get("metrics")
    values = metric_container.get("values") if isinstance(metric_container, Mapping) else None
    if not isinstance(values, list):
        raise TraceContractError("candidate regime features require snapshot metrics")
    metrics = {
        str(item["metric_id"]): item
        for item in values
        if isinstance(item, Mapping) and item.get("metric_id")
    }

    result = []
    for feature in CANDIDATE_REGIME_FEATURES:
        value = feature.extractor(metrics, document)
        result.append(
            {
                "feature_id": feature.feature_id,
                "label": feature.label,
                "value": value,
                "unit": feature.unit,
                "transform": feature.transform,
                "availability": "observed" if value is not None else "unavailable",
                "source_metric_ids": list(feature.source_metric_ids),
            }
        )
    return result
