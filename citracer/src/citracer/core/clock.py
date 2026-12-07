from __future__ import annotations

from collections.abc import Mapping
from typing import Any


CLOCK_ALIGNMENT_METHOD = "bracketed_linear_interpolation"


def build_clock_alignment(
    start_probes: Mapping[str, Any],
    finish_probes: Mapping[str, Any],
) -> dict[str, Any]:
    """Build one clock transform per node from probes bracketing execution."""
    result = {}
    for node_id in sorted(set(start_probes) | set(finish_probes)):
        start = usable_probe(start_probes.get(node_id))
        finish = usable_probe(finish_probes.get(node_id))
        if start is None:
            result[node_id] = {
                "status": "unavailable",
                "method": CLOCK_ALIGNMENT_METHOD,
                "reason_code": "start_clock_probe_missing",
            }
            continue
        if finish is None:
            result[node_id] = static_alignment(
                start,
                reason_code="finish_clock_probe_missing",
            )
            continue

        start_remote = float(start["remote_sampled_at_unix"])
        finish_remote = float(finish["remote_sampled_at_unix"])
        start_controller = float(start["controller_midpoint_unix"])
        finish_controller = float(finish["controller_midpoint_unix"])
        if finish_remote <= start_remote or finish_controller <= start_controller:
            result[node_id] = static_alignment(
                start,
                reason_code="clock_probe_order_invalid",
            )
            continue

        start_offset = float(start["remote_minus_controller_ms"])
        finish_offset = float(finish["remote_minus_controller_ms"])
        span_ms = (finish_controller - start_controller) * 1000.0
        drift_ms = finish_offset - start_offset
        result[node_id] = {
            "status": "available",
            "method": CLOCK_ALIGNMENT_METHOD,
            "start_probe": start,
            "finish_probe": finish,
            "calibration_span_ms": span_ms,
            "offset_drift_ms": drift_ms,
            "drift_rate_ppm": drift_ms / span_ms * 1_000_000.0,
            "uncertainty_ms": max(
                float(start["uncertainty_ms"]),
                float(finish["uncertainty_ms"]),
            ),
        }
    return result


def align_timestamp(timestamp: Any, alignment: Any) -> dict[str, Any] | None:
    """Map one node-local Unix timestamp into the controller clock domain."""
    value = finite_number(timestamp)
    if value is None or not isinstance(alignment, Mapping):
        return None
    if alignment.get("status") not in {"available", "partial"}:
        return None

    compact_start = usable_aligned_endpoint(alignment.get("start"))
    compact_finish = usable_aligned_endpoint(alignment.get("finish"))
    if compact_start is not None and compact_finish is not None:
        return interpolate_endpoint_alignment(value, compact_start, compact_finish)

    start = usable_probe(alignment.get("start_probe"))
    finish = usable_probe(alignment.get("finish_probe"))
    if start is not None and finish is not None:
        start_remote = float(start["remote_sampled_at_unix"])
        finish_remote = float(finish["remote_sampled_at_unix"])
        span = finish_remote - start_remote
        if span <= 0:
            return None
        raw_fraction = (value - start_remote) / span
        fraction = min(max(raw_fraction, 0.0), 1.0)
        start_offset = float(start["remote_minus_controller_ms"])
        finish_offset = float(finish["remote_minus_controller_ms"])
        correction_ms = start_offset + fraction * (finish_offset - start_offset)
        uncertainty_ms = max(
            float(start["uncertainty_ms"]),
            float(finish["uncertainty_ms"]),
        )
        extrapolated = raw_fraction < 0.0 or raw_fraction > 1.0
        if extrapolated:
            uncertainty_ms += abs(finish_offset - start_offset)
        return {
            "status": "partial" if extrapolated else "available",
            "method": CLOCK_ALIGNMENT_METHOD,
            "source_at_unix": value,
            "normalized_at_unix": value - correction_ms / 1000.0,
            "clock_correction_ms": correction_ms,
            "uncertainty_ms": uncertainty_ms,
            "interpolation_fraction": fraction,
            "extrapolated": extrapolated,
        }

    correction_ms = finite_number(alignment.get("clock_correction_ms"))
    uncertainty_ms = finite_number(alignment.get("uncertainty_ms"))
    if correction_ms is None and start is not None:
        correction_ms = float(start["remote_minus_controller_ms"])
        uncertainty_ms = float(start["uncertainty_ms"])
    if correction_ms is None:
        return None
    return {
        "status": str(alignment.get("status") or "partial"),
        "method": str(alignment.get("method") or "static_clock_offset"),
        "source_at_unix": value,
        "normalized_at_unix": value - correction_ms / 1000.0,
        "clock_correction_ms": correction_ms,
        "uncertainty_ms": uncertainty_ms,
        "interpolation_fraction": None,
        "extrapolated": False,
    }


def interval_alignment(
    started_at_unix: Any,
    finished_at_unix: Any,
    alignment: Any,
) -> dict[str, Any]:
    start = align_timestamp(started_at_unix, alignment)
    finish = align_timestamp(finished_at_unix, alignment)
    available = start is not None and finish is not None
    summary: dict[str, Any] = {
        "status": (
            "available"
            if available
            and start["status"] == "available"
            and finish["status"] == "available"
            else "partial" if available else "unavailable"
        ),
        "method": (
            str(alignment.get("method"))
            if isinstance(alignment, Mapping) and alignment.get("method")
            else None
        ),
        "start": start,
        "finish": finish,
    }
    uncertainties = [
        float(item["uncertainty_ms"])
        for item in (start, finish)
        if item is not None and finite_number(item.get("uncertainty_ms")) is not None
    ]
    if uncertainties:
        summary["uncertainty_ms"] = max(uncertainties)
    return summary


def static_alignment(probe: Mapping[str, Any], *, reason_code: str) -> dict[str, Any]:
    return {
        "status": "partial",
        "method": "single_clock_probe",
        "reason_code": reason_code,
        "start_probe": dict(probe),
        "clock_correction_ms": float(probe["remote_minus_controller_ms"]),
        "uncertainty_ms": float(probe["uncertainty_ms"]),
    }


def interpolate_endpoint_alignment(
    value: float,
    start: Mapping[str, Any],
    finish: Mapping[str, Any],
) -> dict[str, Any] | None:
    start_source = float(start["source_at_unix"])
    finish_source = float(finish["source_at_unix"])
    span = finish_source - start_source
    if span <= 0:
        return None
    raw_fraction = (value - start_source) / span
    fraction = min(max(raw_fraction, 0.0), 1.0)
    start_correction = float(start["clock_correction_ms"])
    finish_correction = float(finish["clock_correction_ms"])
    correction_ms = start_correction + fraction * (
        finish_correction - start_correction
    )
    uncertainty_ms = max(
        float(start.get("uncertainty_ms") or 0.0),
        float(finish.get("uncertainty_ms") or 0.0),
    )
    extrapolated = raw_fraction < 0.0 or raw_fraction > 1.0
    if extrapolated:
        uncertainty_ms += abs(finish_correction - start_correction)
    return {
        "status": "partial" if extrapolated else "available",
        "method": str(start.get("method") or CLOCK_ALIGNMENT_METHOD),
        "source_at_unix": value,
        "normalized_at_unix": value - correction_ms / 1000.0,
        "clock_correction_ms": correction_ms,
        "uncertainty_ms": uncertainty_ms,
        "interpolation_fraction": fraction,
        "extrapolated": extrapolated,
    }


def usable_aligned_endpoint(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or value.get("status") not in {
        "available",
        "partial",
    }:
        return None
    required = ("source_at_unix", "clock_correction_ms")
    if any(finite_number(value.get(field)) is None for field in required):
        return None
    return dict(value)


def usable_probe(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or value.get("status") != "available":
        return None
    required = (
        "controller_midpoint_unix",
        "remote_sampled_at_unix",
        "remote_minus_controller_ms",
        "uncertainty_ms",
    )
    if any(finite_number(value.get(field)) is None for field in required):
        return None
    return dict(value)


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        if parsed == parsed and parsed not in {float("inf"), float("-inf")}:
            return parsed
    return None
