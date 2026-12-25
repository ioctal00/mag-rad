from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import digest

CRITICAL_PATH_SCHEMA_VERSION = "citracer-critical-path-v1"


def build_interval_critical_path(
    intervals: list[dict[str, Any]], logical: Mapping[str, Any]
) -> dict[str, Any]:
    """Find the latest-completing nested execution chain using interval bounds.

    The result is a runtime-DAG critical chain. It does not sum inclusive operator
    times and does not invent a network interval between observed statements.
    """
    gac = next((item for item in intervals if item.get("kind") == "gac_query"), None)
    if gac is None:
        return unavailable("gac_wall_clock_interval_missing")

    regional = [
        item for item in intervals if item.get("kind") == "regional_execution"
    ]
    selected_region, region_unique = latest_completion(regional)
    selected_region_name = (
        str(selected_region.get("region") or "") if selected_region else ""
    )
    selected_regional_execution_id = (
        str(selected_region.get("execution_node_id") or "") if selected_region else ""
    )
    tasks = [
        item
        for item in intervals
        if item.get("kind")
        in {"citus_task_execution", "citus_repartition_stage_execution"}
        and task_belongs_to_selected_region(
            item,
            selected_regional_execution_id=selected_regional_execution_id,
            selected_region_name=selected_region_name,
        )
    ]
    selected_task, task_unique = latest_completion(tasks)

    path = [gac]
    if selected_region is not None:
        path.append(selected_region)
    if selected_task is not None:
        path.append(selected_task)
    path_ids = {str(item["interval_id"]) for item in path}

    slack = []
    for scope, candidates, selected in (
        ("regional_branch", regional, selected_region),
        ("worker_task", tasks, selected_task),
    ):
        if selected is None:
            continue
        selected_bounds = interval_bounds(selected)
        for candidate in candidates:
            candidate_bounds = interval_bounds(candidate)
            slack_bounds = (
                (0.0, 0.0)
                if candidate is selected
                else completion_slack(selected_bounds, candidate_bounds)
            )
            item = {
                "scope": scope,
                "interval_id": candidate["interval_id"],
                "is_critical": candidate is selected,
                "slack_lower_ms": slack_bounds[0],
                "slack_upper_ms": slack_bounds[1],
            }
            slack.append(item)
            candidate["critical_path"] = candidate is selected
            candidate["critical_path_slack"] = {
                "lower_ms": slack_bounds[0],
                "upper_ms": slack_bounds[1],
            }
    gac["critical_path"] = True

    required_task_count = int(
        logical.get("coverage", {})
        .get("actual_worker_plans", {})
        .get("expected_tasks", 0)
        or 0
    )
    matched_task_count = int(
        logical.get("coverage", {})
        .get("actual_worker_plans", {})
        .get("matched_tasks", 0)
        or 0
    )
    complete_matching = required_task_count == matched_task_count
    exact_intervals = all(exact_interval(item) for item in [gac, *regional, *tasks])
    complete = bool(
        selected_region
        and (selected_task or not required_task_count)
        and region_unique
        and (task_unique or not tasks)
        and complete_matching
        and exact_intervals
    )
    status = "complete" if complete else "partial"
    root_bounds = interval_bounds(gac)
    duration_bounds = {
        "lower_ms": max(
            0.0,
            (root_bounds["finish_earliest"] - root_bounds["start_latest"]) * 1000.0,
        ),
        "upper_ms": max(
            0.0,
            (root_bounds["finish_latest"] - root_bounds["start_earliest"]) * 1000.0,
        ),
    }
    result = {
        "schema_version": CRITICAL_PATH_SCHEMA_VERSION,
        "status": status,
        "method": "interval_latest_completion_chain_on_runtime_dag",
        "path_interval_ids": [str(item["interval_id"]) for item in path],
        "path_execution_node_ids": [
            str(item.get("execution_node_id"))
            for item in path
            if item.get("execution_node_id") is not None
        ],
        "path_task_node_ids": [
            str(item.get("task_node_id"))
            for item in path
            if item.get("task_node_id") is not None
        ],
        "duration_bounds_ms": duration_bounds,
        "selected_region": selected_region_name or None,
        "selected_task_interval_id": (
            selected_task.get("interval_id") if selected_task else None
        ),
        "selection_unique_under_clock_bounds": region_unique and (task_unique or not tasks),
        "slack": sorted(slack, key=lambda item: (item["scope"], item["interval_id"])),
        "coverage": {
            "regional_interval_count": len(regional),
            "task_interval_count": len(tasks),
            "expected_task_count": required_task_count,
            "matched_task_count": matched_task_count,
            "exact_interval_contract": exact_intervals,
        },
        "interpretation": (
            "The chain identifies the latest-completing observed GAC, regional, and task "
            "branches. It is exact only when identity, dependency, clock, and interval "
            "coverage are complete. Inclusive EXPLAIN operator times are not summed."
        ),
    }
    result["critical_path_id"] = f"critical-path:{digest(result)}"
    for interval in intervals:
        interval.setdefault("critical_path", str(interval.get("interval_id")) in path_ids)
    return result


def interval_bounds(interval: Mapping[str, Any]) -> dict[str, float]:
    start = float(interval["started_at_unix"])
    finish = float(interval["finished_at_unix"])
    uncertainty = float(interval.get("clock_uncertainty_ms") or 0.0) / 1000.0
    completion = interval.get("completion_window")
    latest_finish = finish + uncertainty
    if isinstance(completion, Mapping) and completion.get("latest_at_unix") is not None:
        latest_finish = max(latest_finish, float(completion["latest_at_unix"]) + uncertainty)
    return {
        "start_earliest": start - uncertainty,
        "start_latest": start + uncertainty,
        "finish_earliest": finish - uncertainty,
        "finish_latest": latest_finish,
    }


def task_belongs_to_selected_region(
    interval: Mapping[str, Any],
    *,
    selected_regional_execution_id: str,
    selected_region_name: str,
) -> bool:
    interval_regional_execution_id = str(interval.get("regional_execution_node_id") or "")
    if selected_regional_execution_id and interval_regional_execution_id:
        return interval_regional_execution_id == selected_regional_execution_id
    return not selected_region_name or str(interval.get("region") or "") == selected_region_name


def latest_completion(
    intervals: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool]:
    if not intervals:
        return None, False
    ordered = sorted(
        intervals,
        key=lambda item: (
            interval_bounds(item)["finish_earliest"],
            interval_bounds(item)["finish_latest"],
            str(item.get("interval_id")),
        ),
        reverse=True,
    )
    selected = ordered[0]
    selected_earliest = interval_bounds(selected)["finish_earliest"]
    competing_latest = max(
        (interval_bounds(item)["finish_latest"] for item in ordered[1:]),
        default=float("-inf"),
    )
    return selected, selected_earliest > competing_latest


def completion_slack(
    selected: Mapping[str, float], candidate: Mapping[str, float]
) -> tuple[float, float]:
    return (
        max(0.0, (selected["finish_earliest"] - candidate["finish_latest"]) * 1000.0),
        max(0.0, (selected["finish_latest"] - candidate["finish_earliest"]) * 1000.0),
    )


def exact_interval(interval: Mapping[str, Any]) -> bool:
    precision = str(interval.get("precision") or "")
    return (
        "sampled" not in precision
        and "unaligned" not in precision
        and not interval.get("completion_window")
    )


def unavailable(reason: str) -> dict[str, Any]:
    return {
        "schema_version": CRITICAL_PATH_SCHEMA_VERSION,
        "status": "unavailable",
        "reason": reason,
        "method": "interval_latest_completion_chain_on_runtime_dag",
        "path_interval_ids": [],
        "path_execution_node_ids": [],
        "path_task_node_ids": [],
        "slack": [],
    }
