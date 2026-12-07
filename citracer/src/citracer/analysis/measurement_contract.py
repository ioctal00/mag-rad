from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import json_value


MEASUREMENT_DEFINITION_FIELDS = (
    "metric_definition_id",
    "formula_version",
    "scope_semantics",
    "payload_semantics",
    "aggregation_law",
)


def with_measurement_definition(
    measurement: Mapping[str, Any],
    *,
    metric_definition_id: str,
    scope_semantics: str,
    payload_semantics: str | None = None,
    aggregation_law: str | None = None,
    formula_version: str = "v1",
) -> dict[str, Any]:
    """Attach the stable definition needed for safe accounting comparisons."""
    result = dict(measurement)
    result["metric_definition_id"] = metric_definition_id
    result["formula_version"] = formula_version
    result["scope_semantics"] = scope_semantics
    if payload_semantics is not None:
        result["payload_semantics"] = payload_semantics
    if aggregation_law is not None:
        result["aggregation_law"] = aggregation_law
    return result


def homogeneous_measurement_definition(
    measurements: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return definition fields shared by every measurement in one rollup."""
    result: dict[str, Any] = {}
    for field in MEASUREMENT_DEFINITION_FIELDS:
        values = {
            serialized_definition_value(item.get(field))
            for item in measurements
            if item.get(field) is not None
        }
        if len(values) == 1:
            result[field] = next(
                item.get(field)
                for item in measurements
                if item.get(field) is not None
            )
        elif len(values) > 1:
            result[field] = "mixed"
    return result


def serialized_definition_value(value: Any) -> str:
    if type(value) is str:
        return value
    return str(json_value(value))


def measurement_value(measurement: Any) -> float | None:
    """Read a numeric measurement without treating booleans as numbers."""
    value = measurement.get("value") if (type(measurement) is dict or isinstance(measurement, Mapping)) else None
    value_type = type(value)
    if value_type is float:
        return value
    if value_type is int:
        return float(value)
    if value is None or value_type is bool:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def measurement_semantics(measurement: Mapping[str, Any]) -> str:
    """Return the strongest available semantic discriminator for a value."""
    return str(
        measurement.get("payload_semantics")
        or measurement.get("semantics")
        or measurement.get("source")
        or measurement.get("measurement_kind")
        or "unknown"
    )
