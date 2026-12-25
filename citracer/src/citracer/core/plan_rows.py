from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


def plan_row_measurement(properties: Mapping[str, Any]) -> dict[str, Any]:
    """Return loop-aware row accounting for one EXPLAIN plan node.

    PostgreSQL reports ``Actual Rows`` per loop (rounded to 2 decimals in
    EXPLAIN JSON). When ``citracer_pg`` attaches unrounded instrumentation
    totals (``Citracer Exact Rows`` / ``Citracer Exact Loops``), those exact
    totals are preferred directly over ``Actual Rows * Actual Loops``.
    Optional ``Workers`` detail is retained for drill-down and must not be
    added to the parent value a second time.
    """
    per_loop = finite_number(properties.get("Actual Rows"))
    exact_rows = finite_number(properties.get("Citracer Exact Rows"))
    exact_loops = finite_number(properties.get("Citracer Exact Loops"))
    loops = exact_loops if exact_loops is not None else finite_number(properties.get("Actual Loops"))
    worker_detail = properties.get("Workers")
    worker_detail_count = len(worker_detail) if isinstance(worker_detail, list) else 0

    if exact_rows is not None:
        effective_per_loop = (
            per_loop
            if per_loop is not None
            else (exact_rows / loops if loops is not None and loops > 0 else 0.0)
        )
        return {
            "availability": "complete" if loops is not None else "partial",
            "actual_rows_per_loop": effective_per_loop,
            "actual_loops": loops,
            "effective_rows_total": exact_rows,
            "effective_rows_source": "citracer_exact_instrumentation",
            "loops_defaulted_to_one": loops is None,
            "row_accounting_scope": "parent_operator_summary",
            "parallel_detail_policy": "parent_summary_only",
            "parallel_worker_detail_count": worker_detail_count,
            "interpretation": (
                "effective_rows_total comes directly from unrounded "
                "PlanState->instrument ntuples (including parallel workers); "
                "Workers detail is not added again"
            ),
        }

    if per_loop is None:
        return {
            "availability": "unavailable",
            "actual_rows_per_loop": None,
            "actual_loops": loops,
            "effective_rows_total": None,
            "effective_rows_source": "unavailable",
            "row_accounting_scope": "parent_operator_summary",
            "parallel_detail_policy": "parent_summary_only",
        }

    effective_loops = loops if loops is not None else 1.0
    return {
        "availability": "complete" if loops is not None else "partial",
        "actual_rows_per_loop": per_loop,
        "actual_loops": loops,
        "effective_rows_total": per_loop * effective_loops,
        "effective_rows_source": "explain_analyze_actual_rows_and_loops",
        "loops_defaulted_to_one": loops is None,
        "row_accounting_scope": "parent_operator_summary",
        "parallel_detail_policy": "parent_summary_only",
        "parallel_worker_detail_count": worker_detail_count,
        "interpretation": (
            "effective_rows_total = actual_rows_per_loop * actual_loops; "
            "Workers detail is not added again"
        ),
    }


def effective_rows_removed_by_filter(properties: Mapping[str, Any]) -> float | None:
    """Return exact total rows removed by filter when captured, else per-loop * loops."""
    exact = finite_number(properties.get("Citracer Exact Rows Removed by Filter"))
    if exact is not None:
        return exact
    per_loop = finite_number(properties.get("Rows Removed by Filter"))
    if per_loop is None:
        return None
    loops = finite_number(properties.get("Citracer Exact Loops"))
    if loops is None:
        loops = finite_number(properties.get("Actual Loops"))
    effective_loops = loops if loops is not None else 1.0
    return per_loop * effective_loops


def effective_rows(properties: Mapping[str, Any]) -> float | None:
    value = plan_row_measurement(properties).get("effective_rows_total")
    return float(value) if isinstance(value, (int, float)) else None


def finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None
