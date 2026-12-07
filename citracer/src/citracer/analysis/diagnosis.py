from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import digest

DIAGNOSIS_SCHEMA_VERSION = "citracer-diagnosis-overview-v1"


def build_diagnosis_overview(document: Mapping[str, Any]) -> dict[str, Any]:
    logical = mapping(document.get("operator_execution_graph"))
    temporal = mapping(document.get("temporal_execution_view"))
    regime = mapping(document.get("regime_characterization"))
    snapshot = mapping(document.get("canonical_snapshot"))
    critical = mapping(temporal.get("critical_path"))
    intervals = [
        item for item in temporal.get("wall_clock_intervals", []) if isinstance(item, Mapping)
    ]
    wall_clock = next(
        (float(item["duration_ms"]) for item in intervals if item.get("kind") == "gac_query"),
        None,
    )
    findings: list[dict[str, Any]] = []

    spill = metric_signal(regime, "spill_operator_count")
    spill_refs = list(spill.get("evidence_refs") or []) if spill else []
    critical_operator_ids = operators_on_critical_task(logical, critical)
    spill_on_critical = sorted(set(spill_refs) & critical_operator_ids)
    if spill and number(spill.get("value"), 0.0) > 0:
        count = int(number(spill.get("value"), 0.0))
        findings.append(
            finding(
                category="resource",
                severity="warning",
                title="Temporary spill observed",
                statement=(
                    f"Spill evidence appears on {count} operator instance(s). "
                    + (
                        f"{len(spill_on_critical)} instance(s) belong to the observed critical chain."
                        if spill_on_critical
                        else "None is proven to belong to the observed critical chain."
                    )
                ),
                certainty=availability(spill),
                scope="linked_plan_operators",
                phenomenon="disk_spill",
                exposed_time={"status": "unavailable"},
                critical_path_relation=(
                    "on_selected_chain" if spill_on_critical else "not_proven_on_chain"
                ),
                counterevidence=(
                    []
                    if spill_on_critical
                    else ["No spill operator is proven to lie on the selected completion chain."]
                ),
                alternative_explanations=[
                    "Remote-path, computation, or scheduling delay may dominate wall time."
                ],
                evidence_refs=spill_refs,
                metric_refs=[
                    "spill_operator_count",
                    "statement_temp_written_blocks_max",
                    "external_sort_operator_count",
                    "multi_batch_hash_operator_count",
                ],
            )
        )

    selected_region = critical.get("selected_region")
    if selected_region:
        region_interval = next(
            (
                item
                for item in intervals
                if item.get("kind") == "regional_execution"
                and item.get("region") == selected_region
                and item.get("interval_id") in critical.get("path_interval_ids", [])
            ),
            None,
        )
        duration = number(region_interval.get("duration_ms")) if region_interval else None
        share = duration / wall_clock if duration is not None and wall_clock else None
        share_text = f" ({share:.0%} of GAC wall time)" if share is not None else ""
        findings.append(
            finding(
                category="timing",
                severity="info",
                title=f"{str(selected_region).upper()} branch completed last",
                statement=(
                    f"The {selected_region.upper()} regional branch is on the observed critical "
                    f"chain{share_text}. This identifies the latest branch, not an isolated WAN cause."
                ),
                certainty=str(critical.get("status") or "partial"),
                scope=f"regional_execution:{selected_region}",
                phenomenon="latest_observed_completion",
                exposed_time={
                    "duration_ms": duration,
                    "share_of_gac_wall_clock": share,
                    "availability": "complete" if duration is not None else "unavailable",
                },
                critical_path_relation="on_selected_chain",
                counterevidence=(
                    []
                    if critical.get("selection_unique_under_clock_bounds")
                    else ["Clock bounds do not prove a unique latest branch."]
                ),
                alternative_explanations=[
                    "Regional computation, queueing, serialization, or remote transfer may contribute."
                ],
                evidence_refs=(
                    [str(region_interval.get("execution_node_id"))]
                    if region_interval and region_interval.get("execution_node_id")
                    else []
                ),
                metric_refs=[],
            )
        )

    drf = metric_signal(regime, "drf_rows")
    if drf and drf.get("value") is not None:
        value = float(drf["value"])
        findings.append(
            finding(
                category="data_flow",
                severity="info",
                title="Regional row reduction",
                statement=(
                    f"DRF is {value:.3g}: each regional output row represents about "
                    f"{value:.3g} scanned worker rows. This is a flow ratio, not a time contribution."
                ),
                certainty=availability(drf),
                scope="regional_and_worker_execution",
                phenomenon="regional_row_reduction",
                exposed_time={"status": "not_applicable"},
                critical_path_relation="not_inferred_from_flow_ratio",
                counterevidence=["DRF does not measure elapsed time or network bytes."],
                alternative_explanations=[
                    "A high reduction factor can coexist with expensive regional processing."
                ],
                evidence_refs=list(drf.get("evidence_refs") or []),
                metric_refs=["drf_rows"],
            )
        )

    quality = mapping(snapshot.get("quality"))
    if quality.get("status") != "complete":
        findings.append(
            finding(
                category="evidence",
                severity="warning",
                title="Reconstruction is partial",
                statement=(
                    "Some task, plan, or timing associations are incomplete. Findings retain "
                    "their local evidence but must not be generalized to missing branches."
                ),
                certainty="partial",
                scope="whole_execution",
                phenomenon="incomplete_reconstruction",
                exposed_time={"status": "not_applicable"},
                critical_path_relation="unknown",
                counterevidence=[],
                alternative_explanations=[
                    "Missing evidence can hide additional task, timing, or plan behavior."
                ],
                evidence_refs=[],
                metric_refs=[],
            )
        )

    concurrency = mapping(mapping(temporal.get("concurrency")).get("worker_tasks"))
    clock_uncertainties = [
        float(item["clock_uncertainty_ms"])
        for item in intervals
        if isinstance(item.get("clock_uncertainty_ms"), (int, float))
    ]
    result = {
        "schema_version": DIAGNOSIS_SCHEMA_VERSION,
        "summary": {
            "wall_clock_ms": wall_clock,
            "critical_path_status": critical.get("status") or "unavailable",
            "critical_path_duration_bounds_ms": critical.get("duration_bounds_ms"),
            "peak_worker_task_concurrency": concurrency.get("max_observed_concurrency"),
            "average_worker_task_concurrency": concurrency.get(
                "average_concurrency"
            ),
            "worker_task_busy_span_ms": concurrency.get("busy_span_ms"),
            "max_clock_uncertainty_ms": max(clock_uncertainties, default=None),
            "evidence_status": quality.get("status") or "partial",
        },
        "findings": findings,
        "regime_memberships": list(regime.get("prototype_memberships") or []),
        "interpretation": {
            "causal_claims": False,
            "ranking": "findings are grouped observations, not a universal pressure ranking",
            "fcm": (
                "prototype memberships are descriptive when supplied by a frozen external model"
            ),
        },
    }
    result["diagnosis_id"] = f"diagnosis:{digest(result)}"
    return result


def finding(
    *,
    category: str,
    severity: str,
    title: str,
    statement: str,
    certainty: str,
    scope: str,
    phenomenon: str,
    exposed_time: Mapping[str, Any],
    critical_path_relation: str,
    counterevidence: list[str],
    alternative_explanations: list[str],
    evidence_refs: list[str],
    metric_refs: list[str],
) -> dict[str, Any]:
    value = {
        "category": category,
        "severity": severity,
        "title": title,
        "statement": statement,
        "certainty": certainty,
        "scope": scope,
        "phenomenon": phenomenon,
        "exposed_time": dict(exposed_time),
        "critical_path_relation": critical_path_relation,
        "counterevidence": counterevidence,
        "alternative_explanations": alternative_explanations,
        "evidence_refs": sorted(set(evidence_refs)),
        "metric_refs": metric_refs,
        "drilldown_targets": sorted(set(evidence_refs)),
        "causal_claim": False,
    }
    value["finding_id"] = f"finding:{digest(value)}"
    return value


def operators_on_critical_task(
    logical: Mapping[str, Any], critical: Mapping[str, Any]
) -> set[str]:
    task_ids = {str(value) for value in critical.get("path_task_node_ids", [])}
    worker_ids = {
        str(edge.get("target"))
        for edge in logical.get("edges", [])
        if edge.get("relation") == "actual_worker_execution"
        and str(edge.get("source")) in task_ids
    }
    roots = {
        str(edge.get("target"))
        for edge in logical.get("edges", [])
        if edge.get("relation") == "actual_worker_plan"
        and str(edge.get("source")) in worker_ids
    }
    children: dict[str, list[str]] = {}
    for edge in logical.get("edges", []):
        if edge.get("relation") != "plan_child":
            continue
        children.setdefault(str(edge.get("source")), []).append(str(edge.get("target")))
    result = set()
    stack = list(roots)
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        stack.extend(children.get(current, []))
    return result


def metric_signal(regime: Mapping[str, Any], metric_id: str) -> Mapping[str, Any] | None:
    for domain in regime.get("domains", []):
        if not isinstance(domain, Mapping):
            continue
        for signal in domain.get("signals", []):
            if isinstance(signal, Mapping) and (
                signal.get("metric_id") == metric_id or signal.get("name") == metric_id
            ):
                return signal
    return None


def availability(signal: Mapping[str, Any]) -> str:
    coverage = signal.get("coverage")
    if isinstance(coverage, Mapping):
        return str(coverage.get("status") or "unavailable")
    return "complete" if signal.get("availability") == "observed" else "unavailable"


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def number(value: Any, default: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)
