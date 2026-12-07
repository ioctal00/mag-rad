from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from typing import Any

from citracer.analysis.metric_catalog import METRIC_BY_ID, metric_regime_role
from citracer.core.model import TraceContractError, digest, json_value

FCM_MODEL_SCHEMA_VERSION = "citracer-fcm-model-v1"
FCM_PROJECTION_SCHEMA_VERSION = "citracer-fcm-projection-v1"


def project_fcm(
    document: Mapping[str, Any], model: Mapping[str, Any]
) -> dict[str, Any]:
    """Project one snapshot through an already frozen descriptive FCM model."""
    validate_fcm_model(model)
    snapshot = document.get("canonical_snapshot")
    if not isinstance(snapshot, Mapping):
        raise TraceContractError("FCM projection requires a canonical snapshot")
    validate_metric_catalog_compatibility(snapshot, model)

    observed = snapshot_metrics(snapshot)
    features = list(model["features"])
    task_coverage_metric = observed.get("task_plan_coverage_ratio")
    task_coverage = (
        finite_number(task_coverage_metric.get("value"))
        if task_coverage_metric is not None
        else None
    )
    minimum_task_coverage = float(model.get("minimum_task_plan_coverage", 1.0))
    quality_gates = {
        "task_plan_coverage": {
            "value": task_coverage,
            "minimum": minimum_task_coverage,
            "passed": (
                task_coverage is not None and task_coverage >= minimum_task_coverage
            ),
            "metric_id": "task_plan_coverage_ratio",
        }
    }
    if task_coverage is None or task_coverage < minimum_task_coverage:
        result = {
            "schema_version": FCM_PROJECTION_SCHEMA_VERSION,
            "model_id": model["model_id"],
            "snapshot_id": snapshot.get("snapshot_id"),
            "availability": "unavailable",
            "feature_coverage": 0.0,
            "used_features": [],
            "missing_features": [],
            "memberships": [],
            "quality_gates": quality_gates,
            "abstention_reason": (
                "task_plan_coverage_unavailable"
                if task_coverage is None
                else "task_plan_coverage_below_frozen_minimum"
            ),
            "evidence_refs": sorted(
                str(value)
                for value in (task_coverage_metric or {}).get("evidence_refs") or []
            ),
            "interpretation": projection_interpretation(),
        }
        result["projection_id"] = f"fcm-projection:{digest(result)}"
        return result
    available: list[tuple[Mapping[str, Any], float, Mapping[str, Any]]] = []
    missing: list[str] = []
    evidence_refs: set[str] = set()
    for feature in features:
        metric_id = str(feature["metric_id"])
        metric = observed.get(metric_id)
        if metric is None:
            missing.append(metric_id)
            continue
        value = finite_number(metric.get("value"))
        if value is None or metric.get("availability") != "observed":
            missing.append(metric_id)
            continue
        transformed = transform(value, str(feature.get("transform") or "identity"))
        coordinate = (transformed - float(feature.get("center", 0.0))) / float(
            feature.get("scale", 1.0)
        )
        available.append((feature, coordinate, metric))
        evidence_refs.update(str(value) for value in metric.get("evidence_refs") or [])

    coverage = len(available) / len(features)
    minimum = float(model.get("minimum_feature_fraction", 1.0))
    if coverage < minimum or not available:
        result = {
            "schema_version": FCM_PROJECTION_SCHEMA_VERSION,
            "model_id": model["model_id"],
            "snapshot_id": snapshot.get("snapshot_id"),
            "availability": "unavailable",
            "feature_coverage": coverage,
            "used_features": [str(item[0]["metric_id"]) for item in available],
            "missing_features": missing,
            "memberships": [],
            "quality_gates": quality_gates,
            "abstention_reason": "insufficient_feature_coverage",
            "evidence_refs": sorted(evidence_refs),
            "interpretation": projection_interpretation(),
        }
        result["projection_id"] = f"fcm-projection:{digest(result)}"
        return result

    distances = [
        prototype_distance(available, prototype)
        for prototype in model["prototypes"]
    ]
    memberships = fuzzy_memberships(distances, float(model.get("fuzzifier", 2.0)))
    values = [
        {
            "prototype_id": prototype["prototype_id"],
            "label": prototype.get("label") or prototype["prototype_id"],
            "membership": membership,
            "distance": distance,
        }
        for prototype, membership, distance in zip(
            model["prototypes"], memberships, distances, strict=True
        )
    ]
    values.sort(key=lambda item: (-item["membership"], str(item["prototype_id"])))
    result = {
        "schema_version": FCM_PROJECTION_SCHEMA_VERSION,
        "model_id": model["model_id"],
        "snapshot_id": snapshot.get("snapshot_id"),
        "availability": "complete" if coverage == 1.0 else "partial",
        "feature_coverage": coverage,
        "used_features": [str(item[0]["metric_id"]) for item in available],
        "missing_features": missing,
        "memberships": values,
        "quality_gates": quality_gates,
        "abstention_reason": None,
        "evidence_refs": sorted(evidence_refs),
        "interpretation": projection_interpretation(),
    }
    result["projection_id"] = f"fcm-projection:{digest(result)}"
    return result


def attach_fcm_projection(
    document: Mapping[str, Any], model: Mapping[str, Any]
) -> dict[str, Any]:
    """Return an enriched trace while preserving the measured snapshot identity."""
    from citracer.analysis.diagnosis import build_diagnosis_overview
    from citracer.trace.document import trace_document_id, validate_trace_document

    validate_trace_document(document)
    result = copy.deepcopy(json_value(document))
    projection = project_fcm(result, model)
    analysis = result.setdefault("analysis_extensions", {})
    analysis["fcm_projection"] = projection
    regime = result.setdefault("regime_characterization", {})
    regime["prototype_memberships"] = [
        {
            "prototype_id": item["prototype_id"],
            "label": item["label"],
            "membership": item["membership"],
            "distance": item["distance"],
            "model_id": projection["model_id"],
            "availability": projection["availability"],
        }
        for item in projection["memberships"]
    ]
    result["diagnosis_overview"] = build_diagnosis_overview(result)
    result["document_id"] = trace_document_id(result)
    return result


def validate_fcm_model(model: Mapping[str, Any]) -> None:
    if model.get("schema_version") != FCM_MODEL_SCHEMA_VERSION:
        raise TraceContractError("unsupported FCM model schema")
    if not model.get("model_id"):
        raise TraceContractError("FCM model requires model_id")
    fuzzifier = finite_number(model.get("fuzzifier", 2.0))
    if fuzzifier is None or fuzzifier <= 1.0:
        raise TraceContractError("FCM fuzzifier must be greater than one")
    minimum = finite_number(model.get("minimum_feature_fraction", 1.0))
    if minimum is None or not 0 < minimum <= 1:
        raise TraceContractError("minimum_feature_fraction must be in (0, 1]")
    minimum_task_coverage = finite_number(
        model.get("minimum_task_plan_coverage", 1.0)
    )
    if minimum_task_coverage is None or not 0 < minimum_task_coverage <= 1:
        raise TraceContractError("minimum_task_plan_coverage must be in (0, 1]")
    features = model.get("features")
    prototypes = model.get("prototypes")
    if not isinstance(features, list) or not features:
        raise TraceContractError("FCM model requires features")
    if not isinstance(prototypes, list) or len(prototypes) < 2:
        raise TraceContractError("FCM model requires at least two prototypes")
    feature_ids: list[str] = []
    for feature in features:
        if not isinstance(feature, Mapping) or not feature.get("metric_id"):
            raise TraceContractError("each FCM feature requires metric_id")
        metric_id = str(feature["metric_id"])
        if metric_id in feature_ids:
            raise TraceContractError(f"duplicate FCM feature: {metric_id}")
        if model.get("metric_catalog_version") is not None and metric_id not in METRIC_BY_ID:
            raise TraceContractError(f"unknown catalog metric in FCM model: {metric_id}")
        if metric_id in METRIC_BY_ID and metric_regime_role(metric_id) != "eligible":
            raise TraceContractError(
                f"FCM feature {metric_id} is {metric_regime_role(metric_id)}, not eligible"
            )
        feature_ids.append(metric_id)
        scale = finite_number(feature.get("scale", 1.0))
        weight = finite_number(feature.get("weight", 1.0))
        if scale is None or scale <= 0:
            raise TraceContractError(f"FCM feature {metric_id} requires positive scale")
        if weight is None or weight <= 0:
            raise TraceContractError(f"FCM feature {metric_id} requires positive weight")
        transform(0.0, str(feature.get("transform") or "identity"))
    prototype_ids: set[str] = set()
    for prototype in prototypes:
        if not isinstance(prototype, Mapping) or not prototype.get("prototype_id"):
            raise TraceContractError("each FCM prototype requires prototype_id")
        prototype_id = str(prototype["prototype_id"])
        if prototype_id in prototype_ids:
            raise TraceContractError(f"duplicate FCM prototype: {prototype_id}")
        prototype_ids.add(prototype_id)
        coordinates = prototype.get("coordinates")
        if not isinstance(coordinates, Mapping):
            raise TraceContractError(f"FCM prototype {prototype_id} requires coordinates")
        if set(str(value) for value in coordinates) != set(feature_ids):
            raise TraceContractError(
                f"FCM prototype {prototype_id} coordinates must match model features"
            )
        if any(finite_number(value) is None for value in coordinates.values()):
            raise TraceContractError(f"FCM prototype {prototype_id} has invalid coordinates")


def validate_metric_catalog_compatibility(
    snapshot: Mapping[str, Any], model: Mapping[str, Any]
) -> None:
    expected = model.get("metric_catalog_version")
    if expected is None:
        return
    metrics = snapshot.get("metrics")
    observed = (
        metrics.get("metric_catalog_version")
        if isinstance(metrics, Mapping)
        else None
    )
    if observed != expected:
        raise TraceContractError(
            "FCM model metric catalog does not match the trace snapshot: "
            f"model={expected!r}, snapshot={observed!r}"
        )


def snapshot_metrics(snapshot: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    metrics = snapshot.get("metrics")
    values = metrics.get("values") if isinstance(metrics, Mapping) else None
    if not isinstance(values, list):
        return {}
    return {
        str(item["metric_id"]): item
        for item in values
        if isinstance(item, Mapping) and item.get("metric_id")
    }


def prototype_distance(
    available: list[tuple[Mapping[str, Any], float, Mapping[str, Any]]],
    prototype: Mapping[str, Any],
) -> float:
    coordinates = prototype["coordinates"]
    weighted_square = 0.0
    weight_sum = 0.0
    for feature, value, _metric in available:
        weight = float(feature.get("weight", 1.0))
        center = float(coordinates[str(feature["metric_id"])])
        weighted_square += weight * (value - center) ** 2
        weight_sum += weight
    return math.sqrt(weighted_square / weight_sum)


def fuzzy_memberships(distances: list[float], fuzzifier: float) -> list[float]:
    zero_indices = [index for index, value in enumerate(distances) if value <= 1e-15]
    if zero_indices:
        share = 1.0 / len(zero_indices)
        return [share if index in zero_indices else 0.0 for index in range(len(distances))]
    exponent = 2.0 / (fuzzifier - 1.0)
    memberships = [
        1.0 / sum((distance / other) ** exponent for other in distances)
        for distance in distances
    ]
    total = sum(memberships)
    return [value / total for value in memberships]


def transform(value: float, name: str) -> float:
    if name == "identity":
        return value
    if name == "log1p":
        if value < 0:
            raise TraceContractError("log1p FCM feature cannot be negative")
        return math.log1p(value)
    if name == "signed_log1p":
        return math.copysign(math.log1p(abs(value)), value)
    if name == "arctan_log1p":
        if value < 0:
            raise TraceContractError("arctan_log1p FCM feature cannot be negative")
        return 2.0 / math.pi * math.atan(math.log1p(value))
    raise TraceContractError(f"unsupported FCM feature transform: {name}")


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def projection_interpretation() -> dict[str, Any]:
    return {
        "purpose": "descriptive membership in frozen composite execution prototypes",
        "model_fitted_during_projection": False,
        "membership_is_pressure_share": False,
        "membership_is_causal_probability": False,
        "membership_ranks_interventions": False,
    }
