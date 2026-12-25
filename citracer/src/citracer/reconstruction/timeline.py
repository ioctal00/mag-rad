from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.clock import align_timestamp
from citracer.core.model import digest
from citracer.reconstruction.critical_path import build_interval_critical_path

TEMPORAL_SCHEMA_VERSION = "citracer-temporal-execution-v1"


def build_temporal_execution_view(
    operator_graph: Mapping[str, Any],
    bundle: Mapping[str, Any],
    intermediate_result_graph: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a timeline without pretending that every timing source is equally precise."""
    nodes = {str(node["id"]): node for node in operator_graph.get("nodes", [])}
    edges = list(operator_graph.get("edges", []))
    wall_intervals: list[dict[str, Any]] = []

    query_timing = bundle.get("query_timing")
    if not isinstance(query_timing, Mapping):
        query_timing = {}
    gac_interval = measured_interval(
        interval_id="gac-query",
        kind="gac_query",
        label="GAC query",
        layer="gac",
        start=(
            query_timing.get("normalized_gac_started_at_unix")
            or query_timing.get("gac_started_at_unix")
        ),
        finish=(
            query_timing.get("normalized_gac_finished_at_unix")
            or query_timing.get("gac_finished_at_unix")
        ),
        precision=(
            "aligned_server_clock"
            if query_timing.get("normalized_gac_started_at_unix") is not None
            else "unaligned_server_clock"
        ),
        source=text(query_timing.get("source")) or "gac_statement_interval",
        completion_semantics="GAC statement completed and produced its plan document",
        clock_uncertainty_ms=alignment_uncertainty(query_timing.get("clock_alignment")),
    )
    if gac_interval:
        wall_intervals.append(gac_interval)

    execution_intervals: dict[str, dict[str, Any]] = {}
    for node_id, node in nodes.items():
        kind = str(node.get("kind"))
        if kind not in {"regional_execution", "worker_execution"}:
            continue
        attributes = node.get("attributes", {})
        if not isinstance(attributes, Mapping):
            continue
        region = text(attributes.get("region"))
        host = text(attributes.get("worker_host"))
        if kind == "regional_execution":
            label = f"{region.upper()} regional statement" if region else "Regional statement"
            layer = "regional"
            completion = "regional SQL statement completed; rows may have been streamed earlier"
        else:
            label = host or text(attributes.get("worker_endpoint")) or "Worker task"
            layer = "worker"
            completion = "worker task statement completed; rows may have been streamed earlier"
        interval = interval_from_execution_attributes(
            interval_id=f"execution:{node_id}",
            kind=kind,
            label=label,
            layer=layer,
            region=region or None,
            host=host or None,
            attributes=attributes,
            completion_semantics=completion,
        )
        if interval:
            interval["execution_node_id"] = node_id
            execution_intervals[node_id] = interval
            if kind == "regional_execution":
                wall_intervals.append(interval)

    task_intervals = bind_worker_intervals_to_tasks(nodes, edges, execution_intervals)
    wall_intervals.extend(task_intervals)
    repartition_stage_intervals = bind_repartition_worker_intervals(
        nodes, edges, execution_intervals
    )
    wall_intervals.extend(repartition_stage_intervals)
    stage_barriers = build_stage_barriers(
        intermediate_result_graph or {},
        execution_intervals,
    )

    owner_by_operator, root_operator_ids = operator_owners(nodes, edges)
    annotate_causal_display(
        wall_intervals,
        edges,
        owner_by_operator,
    )
    operator_timings: list[dict[str, Any]] = []
    first_row_milestones: list[dict[str, Any]] = []
    for node_id, node in nodes.items():
        kind = str(node.get("kind"))
        if kind not in {"gac_operator", "regional_operator", "worker_operator"}:
            continue
        if kind == "worker_operator" and node_id not in owner_by_operator:
            # Auxiliary auto_explain statements remain in the canonical graph. Only
            # plans bound to a Citus task belong on the execution timeline.
            continue
        attributes = node.get("attributes", {})
        properties = attributes.get("properties", {}) if isinstance(attributes, Mapping) else {}
        if not isinstance(properties, Mapping):
            continue
        startup_ms = number(properties.get("Actual Startup Time"))
        total_ms = number(properties.get("Actual Total Time"))
        observed_loops = number(properties.get("Actual Loops"))
        loops = observed_loops if observed_loops is not None else 1.0
        if startup_ms is None and total_ms is None:
            continue
        owner = owner_by_operator.get(node_id)
        relative = {
            "operator_node_id": node_id,
            "operator_kind": kind,
            "node_type": text(properties.get("Node Type")) or "operator",
            "plan_path": list(attributes.get("plan_path") or []),
            "owner_execution_node_id": owner,
            "startup_elapsed_ms": startup_ms,
            "total_elapsed_ms": total_ms,
            "loops": loops,
            "time_basis": "node_local_inclusive_average_per_loop",
            "async_capable": boolean_or_none(properties.get("Async Capable")),
            "interpretation": (
                "EXPLAIN operator times are inclusive and may overlap with child times; "
                "they must not be summed as independent costs"
            ),
        }
        anchor = gac_interval if owner == "gac" else execution_intervals.get(owner or "")
        if anchor and loops == 1.0 and node_id in root_operator_ids:
            if startup_ms is not None:
                relative["derived_first_row_at_unix"] = (
                    anchor["started_at_unix"] + startup_ms / 1000.0
                )
            relative["wall_clock_projection"] = "root_first_row_only"
        else:
            relative["wall_clock_projection"] = "not_projected"
        operator_timings.append(relative)

        if (
            owner in {"gac", *execution_intervals.keys()}
            and startup_ms is not None
            and loops == 1.0
            and node_id in root_operator_ids
            and relative.get("derived_first_row_at_unix") is not None
        ):
            first_row_milestones.append(
                {
                    "milestone_id": f"first-row:{node_id}",
                    "kind": "first_row_available",
                    "at_unix": relative["derived_first_row_at_unix"],
                    "owner_execution_node_id": owner,
                    "precision": "derived_from_explain_startup_time",
                    "interpretation": (
                        "approximate time when the root operator produced its first row"
                    ),
                }
            )

    async_summary = async_execution_summary(
        nodes,
        wall_intervals,
        bundle.get("fdw_async_context"),
    )
    concurrency = {
        "regional": concurrency_summary(
            [item for item in wall_intervals if item["kind"] == "regional_execution"]
        ),
        "worker_tasks": concurrency_summary(
            [
                item
                for item in wall_intervals
                if item["kind"]
                in {
                    "citus_task_execution",
                    "citus_repartition_stage_execution",
                }
            ]
        ),
    }
    parallelism = parallelism_layers(
        nodes,
        edges,
        wall_intervals,
        owner_by_operator,
        async_summary,
        concurrency,
    )
    wall_intervals.sort(
        key=lambda item: (
            item["started_at_unix"],
            item["finished_at_unix"],
            item["interval_id"],
        )
    )
    operator_timings.sort(
        key=lambda item: (
            str(item.get("owner_execution_node_id")),
            tuple(item.get("plan_path") or []),
            item["operator_node_id"],
        )
    )
    critical_path = build_interval_critical_path(wall_intervals, operator_graph)
    view = {
        "schema_version": TEMPORAL_SCHEMA_VERSION,
        "time_contract": {
            "shared_wall_clock": (
                "server log epochs, database clock markers, and query_start timestamps"
            ),
            "sampled_bounds": (
                "first_seen and last_seen constrain activity but are not exact completion times"
            ),
            "operator_time": (
                "EXPLAIN startup/total times are node-local elapsed values, inclusive, and "
                "averaged per loop; only a root node can be anchored to statement start"
            ),
            "result_return": (
                "statement completion is recorded; first-row time is derived only when available"
            ),
            "fdw_cursor": (
                "auto_explain duration for a remote DECLARE CURSOR is retained, but its log "
                "timestamp is not treated as the result-return time because logging may be "
                "deferred until cursor cleanup"
            ),
            "clock_requirement": (
                "cross-host overlap assumes synchronized host clocks; clock uncertainty is not "
                "silently converted into exact ordering"
            ),
            "causal_display": (
                "raw timestamps remain authoritative; a separate display projection may place a "
                "causally linked child inside its parent only when the boundary violation is no "
                "larger than their combined clock uncertainty"
            ),
        },
        "wall_clock_intervals": wall_intervals,
        "operator_timings": operator_timings,
        "milestones": first_row_milestones + stage_barriers["milestones"],
        "stage_barriers": stage_barriers,
        "concurrency": concurrency,
        "parallelism_layers": parallelism,
        "async_execution": async_summary,
        "critical_path": critical_path,
        "coverage": temporal_coverage(
            wall_intervals,
            operator_timings,
            nodes,
            execution_intervals,
        ),
    }
    view["timeline_id"] = f"timeline:{digest(view)}"
    return view


def build_stage_barriers(
    intermediate_result_graph: Mapping[str, Any],
    execution_intervals: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Describe repartition phase boundaries without inventing fragment timestamps."""
    graph_nodes = [
        node for node in intermediate_result_graph.get("nodes", []) if isinstance(node, Mapping)
    ]
    target_partitions = [
        target
        for target in intermediate_result_graph.get("target_partitions", [])
        if isinstance(target, Mapping)
    ]
    if not graph_nodes and not target_partitions:
        return {
            "schema_version": "citracer-stage-barriers-v1",
            "status": "unavailable",
            "regions": [],
            "milestones": [],
            "interpretation": (
                "No intermediate-result timing evidence is available for this trace."
            ),
        }

    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in graph_nodes:
        by_kind[str(node.get("kind") or "")].append(node)
    attempt_by_id = {
        str(node.get("id")): node for node in by_kind["transfer_attempt"] if node.get("id")
    }
    regions = sorted(
        {
            text(as_mapping(node.get("attributes")).get("region"))
            for node in graph_nodes
            if text(as_mapping(node.get("attributes")).get("region"))
        }
        | {text(target.get("region")) for target in target_partitions if text(target.get("region"))}
    )
    region_records = []
    all_milestones = []
    for region in regions:
        result_sets = region_nodes(by_kind["intermediate_result"], region)
        fragments = region_nodes(by_kind["produced_fragment"], region)
        attempts = region_nodes(by_kind["transfer_attempt"], region)
        reads = region_nodes(by_kind["consumer_read"], region)
        targets = [target for target in target_partitions if text(target.get("region")) == region]

        producer_finishes = timing_values(
            fragments, "producer_timing", "finished_at_unix"
        ) or timing_values(result_sets, "producer_timing", "finished_at_unix")
        transfer_starts = timing_values(attempts, "timing", "started_at_unix")
        transfer_finishes = timing_values(attempts, "timing", "finished_at_unix")
        consumer_starts = timing_values(reads, "timing", "started_at_unix")
        consumer_finishes = timing_values(reads, "timing", "finished_at_unix")
        target_readiness = target_readiness_times(targets, attempt_by_id)
        regional_finishes = [
            float(interval["finished_at_unix"])
            for interval in execution_intervals.values()
            if interval.get("kind") == "regional_execution"
            and text(interval.get("region")) == region
            and number(interval.get("finished_at_unix")) is not None
        ]

        milestone_specs = [
            (
                "first_fragment_available_bound",
                "First fragment available (bound)",
                min(producer_finishes) if producer_finishes else None,
                "derived_producer_completion_bound",
                (
                    "Earliest completed producer statement; per-fragment emission "
                    "time is not captured."
                ),
            ),
            (
                "last_fragment_available_bound",
                "Last fragment available (bound)",
                max(producer_finishes) if producer_finishes else None,
                "derived_producer_completion_bound",
                "Latest completed producer statement; per-fragment emission time is not captured.",
            ),
            (
                "first_transfer_started",
                "First transfer started",
                min(transfer_starts) if transfer_starts else None,
                "observed_transfer_interval",
                "Earliest observed fetch_intermediate_results start.",
            ),
            (
                "last_transfer_finished",
                "Last transfer finished",
                max(transfer_finishes) if transfer_finishes else None,
                "observed_transfer_interval",
                "Latest observed fetch_intermediate_results completion.",
            ),
            (
                "first_target_partition_ready",
                "First target partition ready",
                min(target_readiness.values()) if target_readiness else None,
                "derived_from_completed_target_fetches",
                "All observed fragment transfers for the earliest target partition completed.",
            ),
            (
                "first_consumer_join_started",
                "First consumer join started",
                min(consumer_starts) if consumer_starts else None,
                "observed_consumer_statement_interval",
                "Earliest target-side consumer statement start.",
            ),
            (
                "last_consumer_join_finished",
                "Last consumer join finished",
                max(consumer_finishes) if consumer_finishes else None,
                "observed_consumer_statement_interval",
                "Latest target-side consumer statement completion.",
            ),
            (
                "regional_finalization_completed",
                "Regional finalization completed",
                max(regional_finishes) if regional_finishes else None,
                "regional_statement_completion",
                "Regional statement completion; an isolated finalization interval is not captured.",
            ),
        ]
        milestones = [
            stage_milestone(region, kind, label, at, precision, interpretation)
            for kind, label, at, precision, interpretation in milestone_specs
        ]
        all_milestones.extend(item for item in milestones if item["availability"] == "complete")

        last_producer = max(producer_finishes) if producer_finishes else None
        first_transfer = min(transfer_starts) if transfer_starts else None
        last_transfer = max(transfer_finishes) if transfer_finishes else None
        first_consumer = min(consumer_starts) if consumer_starts else None
        readiness_values = sorted(target_readiness.values())
        region_records.append(
            {
                "region": region,
                "status": (
                    "complete"
                    if all(item["availability"] == "complete" for item in milestones)
                    else "partial"
                ),
                "milestones": milestones,
                "producer_to_transfer": barrier_relation(
                    last_producer,
                    first_transfer,
                    left_label="last producer completion bound",
                    right_label="first transfer start",
                ),
                "producer_to_consumer": barrier_relation(
                    last_producer,
                    first_consumer,
                    left_label="last producer completion bound",
                    right_label="first consumer start",
                ),
                "transfer_to_consumer": barrier_relation(
                    last_transfer,
                    first_consumer,
                    left_label="last transfer completion",
                    right_label="first consumer start",
                ),
                "target_readiness": {
                    "availability": "complete" if readiness_values else "unavailable",
                    "target_partition_count": len(targets),
                    "ready_partition_count": len(readiness_values),
                    "spread_ms": (
                        (readiness_values[-1] - readiness_values[0]) * 1000.0
                        if len(readiness_values) > 1
                        else 0.0
                        if readiness_values
                        else None
                    ),
                    "latest_target_partition_ids": sorted(
                        target_id
                        for target_id, at in target_readiness.items()
                        if at == max(readiness_values, default=None)
                    ),
                },
                "phase_durations_ms": {
                    "producer_completion_spread": span_ms(producer_finishes),
                    "transfer_wall_span": phase_span_ms(
                        transfer_starts,
                        transfer_finishes,
                    ),
                    "consumer_wall_span": phase_span_ms(
                        consumer_starts,
                        consumer_finishes,
                    ),
                    "producer_to_first_consumer_gap": gap_between(
                        last_producer,
                        first_consumer,
                    ),
                },
            }
        )

    return {
        "schema_version": "citracer-stage-barriers-v1",
        "status": (
            "complete"
            if region_records and all(item["status"] == "complete" for item in region_records)
            else "partial"
            if region_records
            else "unavailable"
        ),
        "regions": region_records,
        "milestones": sorted(
            all_milestones,
            key=lambda item: (item["at_unix"], item["region"], item["kind"]),
        ),
        "interpretation": (
            "Barrier classifications compare observed or explicitly bounded phase times. "
            "They do not turn PostgreSQL inclusive operator time into wall-clock events."
        ),
    }


def complete_stage_barriers(
    temporal_view: dict[str, Any],
    intermediate_result_graph: Mapping[str, Any],
) -> bool:
    """Add the stage-barrier projection to an existing v1 temporal view."""
    changed = rename_regional_concurrency_bound(temporal_view)
    existing = temporal_view.get("stage_barriers")
    execution_intervals = {
        str(interval.get("execution_node_id")): interval
        for interval in temporal_view.get("wall_clock_intervals", [])
        if isinstance(interval, Mapping) and interval.get("execution_node_id")
    }
    stage_barriers = build_stage_barriers(
        intermediate_result_graph,
        execution_intervals,
    )
    if existing != stage_barriers:
        temporal_view["stage_barriers"] = stage_barriers
        temporal_view["milestones"] = [
            item
            for item in temporal_view.get("milestones", [])
            if not (
                isinstance(item, Mapping)
                and str(item.get("milestone_id") or "").startswith("stage:")
            )
        ] + list(stage_barriers.get("milestones", []))
        changed = True
    if not changed:
        return False
    temporal_view.pop("timeline_id", None)
    temporal_view["timeline_id"] = f"timeline:{digest(temporal_view)}"
    return True


def rename_regional_concurrency_bound(temporal_view: dict[str, Any]) -> bool:
    """Migrate the old overlap-bound name without changing its measured value."""
    changed = False
    async_execution = temporal_view.get("async_execution")
    duration = (
        async_execution.get("duration_evidence") if isinstance(async_execution, Mapping) else None
    )
    layers = temporal_view.get("parallelism_layers")
    gac_layer = layers.get("gac_to_regions") if isinstance(layers, Mapping) else None
    for target in (duration, gac_layer):
        if not isinstance(target, dict) or "minimum_concurrent_time_ms" not in target:
            continue
        target.setdefault(
            "regional_concurrency_excess_lower_bound_ms",
            target["minimum_concurrent_time_ms"],
        )
        target.pop("minimum_concurrent_time_ms", None)
        changed = True
    if isinstance(duration, dict) and changed:
        duration["interpretation"] = (
            "If regional statement durations sum to more than the containing GAC "
            "duration, at least the excess represents concurrent regional work. "
            "This is a lower bound on concurrency, not one wall-clock interval in "
            "which every region was active."
        )
    return changed


def region_nodes(nodes: list[Mapping[str, Any]], region: str) -> list[Mapping[str, Any]]:
    return [
        node for node in nodes if text(as_mapping(node.get("attributes")).get("region")) == region
    ]


def timing_values(
    nodes: list[Mapping[str, Any]], timing_field: str, value_field: str
) -> list[float]:
    values = []
    for node in nodes:
        attributes = as_mapping(node.get("attributes"))
        value = number(as_mapping(attributes.get(timing_field)).get(value_field))
        if value is not None:
            values.append(value)
    return values


def target_readiness_times(
    targets: list[Mapping[str, Any]],
    attempt_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, float]:
    result = {}
    for target in targets:
        input_ready_times = []
        complete = True
        for input_group in target.get("inputs", []):
            if not isinstance(input_group, Mapping):
                complete = False
                continue
            expected = integer_or_none(input_group.get("fragment_count")) or 0
            attempt_ids = [
                str(value) for value in input_group.get("transfer_attempt_ids", []) if value
            ]
            completed_fragments: dict[str, float] = {}
            for attempt_id in attempt_ids:
                attempt = attempt_by_id.get(attempt_id)
                if not isinstance(attempt, Mapping):
                    continue
                attributes = as_mapping(attempt.get("attributes"))
                finish = number(as_mapping(attributes.get("timing")).get("finished_at_unix"))
                fragment_id = text(attributes.get("produced_fragment_id"))
                if finish is not None and fragment_id:
                    completed_fragments[fragment_id] = max(
                        finish, completed_fragments.get(fragment_id, finish)
                    )
            if expected <= 0 or len(completed_fragments) < expected:
                complete = False
                continue
            input_ready_times.append(max(completed_fragments.values()))
        target_id = text(target.get("target_partition_id"))
        if complete and input_ready_times and target_id:
            result[target_id] = max(input_ready_times)
    return result


def stage_milestone(
    region: str,
    kind: str,
    label: str,
    at_unix: float | None,
    precision: str,
    interpretation: str,
) -> dict[str, Any]:
    return {
        "milestone_id": f"stage:{region}:{kind}",
        "kind": kind,
        "label": label,
        "region": region,
        "availability": "complete" if at_unix is not None else "unavailable",
        "at_unix": at_unix,
        "precision": precision if at_unix is not None else "unavailable",
        "interpretation": interpretation,
    }


def barrier_relation(
    left: float | None,
    right: float | None,
    *,
    left_label: str,
    right_label: str,
) -> dict[str, Any]:
    if left is None or right is None:
        return {
            "status": "unavailable",
            "gap_ms": None,
            "interpretation": f"Cannot compare {left_label} with {right_label}.",
        }
    gap_ms = (right - left) * 1000.0
    return {
        "status": "barrier_observed" if gap_ms >= 0 else "pipelining_observed",
        "gap_ms": gap_ms,
        "interpretation": (
            f"{right_label} occurred {'after' if gap_ms >= 0 else 'before'} {left_label}."
        ),
    }


def span_ms(values: list[float]) -> float | None:
    if not values:
        return None
    return (max(values) - min(values)) * 1000.0


def phase_span_ms(starts: list[float], finishes: list[float]) -> float | None:
    if not starts or not finishes:
        return None
    return max((max(finishes) - min(starts)) * 1000.0, 0.0)


def gap_between(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return (right - left) * 1000.0


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def measured_interval(
    *,
    interval_id: str,
    kind: str,
    label: str,
    layer: str,
    start: Any,
    finish: Any,
    precision: str,
    source: str,
    completion_semantics: str,
    region: str | None = None,
    host: str | None = None,
    clock_uncertainty_ms: float | None = None,
) -> dict[str, Any] | None:
    started = number(start)
    finished = number(finish)
    if started is None or finished is None or finished < started:
        return None
    return {
        "interval_id": interval_id,
        "kind": kind,
        "label": label,
        "layer": layer,
        "region": region,
        "host": host,
        "started_at_unix": started,
        "finished_at_unix": finished,
        "duration_ms": (finished - started) * 1000.0,
        "precision": precision,
        "source": source,
        "completion_semantics": completion_semantics,
        "clock_uncertainty_ms": clock_uncertainty_ms,
    }


def interval_from_execution_attributes(
    *,
    interval_id: str,
    kind: str,
    label: str,
    layer: str,
    region: str | None,
    host: str | None,
    attributes: Mapping[str, Any],
    completion_semantics: str,
) -> dict[str, Any] | None:
    source_sql = text(attributes.get("source_remote_sql")).lstrip().upper()
    if kind == "regional_execution" and source_sql.startswith("DECLARE "):
        return sampled_activity_interval(
            interval_id=interval_id,
            kind=kind,
            label=label,
            layer=layer,
            region=region,
            host=host,
            attributes=attributes,
            completion_semantics=(
                "remote cursor activity observed through pg_stat_activity; completion is bounded, "
                "not exact"
            ),
        )
    normalized_start = attributes.get("normalized_started_at_unix")
    normalized_finish = attributes.get("normalized_finished_at_unix")
    aligned = normalized_start is not None and normalized_finish is not None
    timing_source = text(attributes.get("timing_source")) or "captured_statement_interval"
    direct = measured_interval(
        interval_id=interval_id,
        kind=kind,
        label=label,
        layer=layer,
        start=normalized_start if aligned else attributes.get("started_at_unix"),
        finish=normalized_finish if aligned else attributes.get("finished_at_unix"),
        precision=statement_interval_precision(timing_source, aligned=aligned),
        source=timing_source,
        completion_semantics=completion_semantics,
        region=region,
        host=host,
        clock_uncertainty_ms=alignment_uncertainty(attributes.get("clock_alignment")),
    )
    if direct:
        return direct
    return sampled_activity_interval(
        interval_id=interval_id,
        kind=kind,
        label=label,
        layer=layer,
        region=region,
        host=host,
        attributes=attributes,
        completion_semantics=(
            "last observed active; actual completion occurred at or after this sample"
        ),
    )


def statement_interval_precision(source: str, *, aligned: bool) -> str:
    prefix = "aligned" if aligned else "unaligned"
    if source == "postgres_executor_hook_interval":
        return f"{prefix}_executor_hook_clock"
    if "auto_explain" in source:
        return f"{prefix}_auto_explain_log_epoch"
    return f"{prefix}_statement_clock"


def sampled_activity_interval(
    *,
    interval_id: str,
    kind: str,
    label: str,
    layer: str,
    region: str | None,
    host: str | None,
    attributes: Mapping[str, Any],
    completion_semantics: str,
) -> dict[str, Any] | None:
    activity = attributes.get("activity_interval")
    if not isinstance(activity, Mapping):
        return None
    alignment = attributes.get("clock_alignment")
    start = aligned_timestamp(
        activity.get("query_started_at_unix") or activity.get("first_seen_at_unix"),
        alignment,
    )
    finish = aligned_timestamp(activity.get("last_seen_at_unix"), alignment)
    aligned = start is not None and finish is not None
    if not aligned:
        start = activity.get("query_started_at_unix") or activity.get("first_seen_at_unix")
        finish = activity.get("last_seen_at_unix")
    interval = measured_interval(
        interval_id=interval_id,
        kind=kind,
        label=label,
        layer=layer,
        start=start,
        finish=finish,
        precision=("aligned_sampled_lower_bound" if aligned else "unaligned_sampled_lower_bound"),
        source="pg_stat_activity_samples",
        completion_semantics=completion_semantics,
        region=region,
        host=host,
        clock_uncertainty_ms=alignment_uncertainty(alignment),
    )
    if interval is None:
        return None
    absent_at = aligned_timestamp(activity.get("next_absent_at_unix"), alignment)
    if absent_at is None:
        absent_at = number(activity.get("next_absent_at_unix"))
    if absent_at is not None and absent_at >= float(interval["finished_at_unix"]):
        interval["completion_window"] = {
            "earliest_at_unix": interval["finished_at_unix"],
            "latest_at_unix": absent_at,
            "width_ms": (absent_at - float(interval["finished_at_unix"])) * 1000.0,
            "semantics": (
                "the command stopped being observed as active within this sampling window"
            ),
        }
    return interval


def bind_worker_intervals_to_tasks(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    execution_intervals: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for edge in edges:
        relation = str(edge.get("relation") or "")
        if relation not in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
        }:
            continue
        task_id = str(edge.get("source"))
        execution_id = str(edge.get("target"))
        source = execution_intervals.get(execution_id)
        task = nodes.get(task_id)
        if source is None or task is None:
            continue
        attributes = task.get("attributes", {})
        item = dict(source)
        item.update(
            {
                "interval_id": f"task:{task_id}:{execution_id}",
                "kind": (
                    "group_scoped_worker_execution"
                    if relation == "group_scoped_worker_execution"
                    else "citus_task_execution"
                ),
                "label": task_label(attributes, source),
                "task_node_id": task_id,
                "worker_execution_node_id": execution_id,
                "task_id": text(attributes.get("task_id")) or None,
                "shard_id": text(attributes.get("shard_id")) or None,
                "worker_endpoint": text(attributes.get("worker_endpoint")) or None,
            }
        )
        result.append(item)
    return result


def bind_repartition_worker_intervals(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    execution_intervals: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result = []
    for edge in edges:
        if edge.get("relation") != "repartition_stage_worker_execution":
            continue
        edge_attributes = edge.get("attributes", {})
        if not isinstance(edge_attributes, Mapping):
            edge_attributes = {}
        stage_owner_id = str(edge.get("source"))
        regional_execution_id = str(edge_attributes.get("regional_execution_id") or stage_owner_id)
        worker_execution_id = str(edge.get("target"))
        source = execution_intervals.get(worker_execution_id)
        worker = nodes.get(worker_execution_id)
        if source is None or worker is None:
            continue
        attributes = worker.get("attributes", {})
        item = dict(source)
        item.update(
            {
                "interval_id": f"repartition-stage:{worker_execution_id}",
                "kind": "citus_repartition_stage_execution",
                "label": (
                    text(attributes.get("worker_host"))
                    or text(attributes.get("worker_endpoint"))
                    or "Citus repartition stage"
                ),
                "regional_execution_node_id": regional_execution_id,
                "stage_owner_node_id": stage_owner_id,
                "worker_execution_node_id": worker_execution_id,
            }
        )
        result.append(item)
    return result


def annotate_causal_display(
    intervals: list[dict[str, Any]],
    edges: list[Mapping[str, Any]],
    owner_by_operator: Mapping[str, str],
) -> None:
    """Attach a display-only causal projection without changing measured timestamps."""
    by_id = {str(item["interval_id"]): item for item in intervals}
    by_execution = {
        str(item["execution_node_id"]): item
        for item in intervals
        if item.get("execution_node_id")
    }
    gac = by_id.get("gac-query")
    dispatched_regional_ids = {
        str(edge.get("target"))
        for edge in edges
        if edge.get("relation") == "dispatches_to"
    }
    regional_owner_by_task: dict[str, str] = {}
    for edge in edges:
        if edge.get("relation") != "citus_task":
            continue
        owner = owner_by_operator.get(str(edge.get("source")))
        if owner:
            regional_owner_by_task[str(edge.get("target"))] = owner

    for interval in intervals:
        parent: Mapping[str, Any] | None = None
        kind = str(interval.get("kind"))
        execution_id = str(interval.get("execution_node_id") or "")
        if kind == "regional_execution" and execution_id in dispatched_regional_ids:
            parent = gac
        elif kind == "citus_task_execution":
            regional_id = regional_owner_by_task.get(str(interval.get("task_node_id") or ""))
            parent = by_execution.get(regional_id or "")
        elif kind == "citus_repartition_stage_execution":
            parent = by_execution.get(str(interval.get("regional_execution_node_id") or ""))
        if parent is None:
            continue
        interval["parent_interval_id"] = parent.get("interval_id")
        interval["causal_display"] = causal_display_interval(interval, parent)


def causal_display_interval(
    child: Mapping[str, Any],
    parent: Mapping[str, Any],
) -> dict[str, Any]:
    child_start = float(child["started_at_unix"])
    child_finish = float(child["finished_at_unix"])
    parent_display = parent.get("causal_display")
    use_parent_display = (
        isinstance(parent_display, Mapping)
        and parent_display.get("status") == "anchored_within_uncertainty"
    )
    parent_start = float(
        parent_display["started_at_unix"] if use_parent_display else parent["started_at_unix"]
    )
    parent_finish = float(
        parent_display["finished_at_unix"] if use_parent_display else parent["finished_at_unix"]
    )
    duration = max(child_finish - child_start, 0.0)
    parent_duration = max(parent_finish - parent_start, 0.0)
    violation = max(parent_start - child_start, child_finish - parent_finish, 0.0)
    uncertainty_ms = max(float(child.get("clock_uncertainty_ms") or 0.0), 0.0) + max(
        float(parent.get("clock_uncertainty_ms") or 0.0), 0.0
    )
    common = {
        "parent_interval_id": parent.get("interval_id"),
        "raw_started_at_unix": child_start,
        "raw_finished_at_unix": child_finish,
        "boundary_violation_ms": violation * 1000.0,
        "combined_clock_uncertainty_ms": uncertainty_ms,
    }
    if violation <= 1e-9:
        return {
            **common,
            "status": "observed_within_parent",
            "started_at_unix": child_start,
            "finished_at_unix": child_finish,
            "adjustment_ms": 0.0,
            "interpretation": "raw child interval is already inside its causal parent",
        }
    if duration > parent_duration + 1e-9 or violation * 1000.0 > uncertainty_ms + 1e-6:
        return {
            **common,
            "status": "conflicts_with_parent_bounds",
            "started_at_unix": child_start,
            "finished_at_unix": child_finish,
            "adjustment_ms": 0.0,
            "interpretation": (
                "raw child interval conflicts with its causal parent beyond quantified clock "
                "uncertainty; the display is not adjusted"
            ),
        }
    latest_start = parent_finish - duration
    display_start = min(max(child_start, parent_start), latest_start)
    display_finish = display_start + duration
    return {
        **common,
        "status": "anchored_within_uncertainty",
        "started_at_unix": display_start,
        "finished_at_unix": display_finish,
        "adjustment_ms": (display_start - child_start) * 1000.0,
        "interpretation": (
            "display-only causal anchoring preserves duration and raw timestamps; the required "
            "shift is covered by combined parent/child clock uncertainty"
        ),
    }


def parallelism_layers(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    intervals: list[Mapping[str, Any]],
    owner_by_operator: Mapping[str, str],
    async_summary: Mapping[str, Any],
    concurrency: Mapping[str, Any],
) -> dict[str, Any]:
    task_intervals = [
        item
        for item in intervals
        if item.get("kind")
        in {
            "citus_task_execution",
            "citus_repartition_stage_execution",
        }
    ]
    regional = concurrency.get("regional", {})
    duration = async_summary.get("duration_evidence", {})
    minimum_overlap = number(duration.get("regional_concurrency_excess_lower_bound_ms"))
    async_count = int(number(async_summary.get("planner_async_capable_count")) or 0)
    if minimum_overlap is not None and minimum_overlap > 1.0:
        gac_status = "observed_concurrent"
    elif async_count > 0:
        gac_status = "planner_eligible_not_observed"
    else:
        gac_status = "not_observed"

    by_region = grouped_concurrency(task_intervals, "region")
    by_worker = grouped_concurrency(task_intervals, "host")
    intra_task = intra_task_parallelism(nodes, edges, owner_by_operator)
    return {
        "gac_to_regions": {
            "mechanism": "postgres_fdw asynchronous Append branches",
            "status": gac_status,
            "regional_statement_count": int(number(regional.get("interval_count")) or 0),
            "max_observed_concurrency": int(number(regional.get("max_observed_concurrency")) or 0),
            "planner_async_capable_branch_count": async_count,
            "regional_concurrency_excess_lower_bound_ms": minimum_overlap,
            "interpretation": (
                "This level exists only when GAC branches actually overlap; multiple "
                "Foreign Scan nodes alone do not prove parallel execution."
            ),
        },
        "regional_coordinator_to_tasks": {
            "mechanism": "Citus distributed executor task fan-out",
            "task_interval_count": len(task_intervals),
            "by_region": by_region,
            "interpretation": (
                "The regional coordinator forms and schedules shard-oriented tasks."
            ),
        },
        "concurrent_tasks_on_workers": {
            "mechanism": "multiple Citus task connections and PostgreSQL backends",
            "by_worker": by_worker,
            "interpretation": (
                "A worker does not split one task into Citus tasks. It may execute "
                "multiple coordinator-assigned tasks concurrently."
            ),
        },
        "postgresql_parallel_query_inside_task": intra_task,
    }


def grouped_concurrency(intervals: list[Mapping[str, Any]], field: str) -> list[dict[str, Any]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in intervals:
        key = text(item.get(field)) or "unknown"
        groups[key].append(item)
    result = []
    for key, group in sorted(groups.items()):
        summary = concurrency_summary(group, overlap_detail_limit=0)
        result.append(
            {
                field: key,
                "task_interval_count": summary["interval_count"],
                "max_observed_concurrency": summary["max_observed_concurrency"],
                "parallelism_gap": summary["parallelism_gap"],
                "straggler_ratio": summary["straggler_ratio"],
                "slowest_interval_share_of_envelope": summary["slowest_interval_share_of_envelope"],
                "overlap_count": summary["overlap_count"],
                "confirmed_overlap_count": summary["confirmed_overlap_count"],
            }
        )
    return result


def intra_task_parallelism(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    owner_by_operator: Mapping[str, str],
    *,
    detail_limit: int = 24,
) -> dict[str, Any]:
    task_by_execution = {
        str(edge.get("target")): str(edge.get("source"))
        for edge in edges
        if edge.get("relation") == "actual_worker_execution"
    }
    observations = []
    for node_id, owner_id in owner_by_operator.items():
        node = nodes.get(node_id, {})
        if node.get("kind") != "worker_operator":
            continue
        properties = node.get("attributes", {}).get("properties", {})
        if not isinstance(properties, Mapping):
            continue
        node_type = text(properties.get("Node Type"))
        if node_type not in {"Gather", "Gather Merge"}:
            continue
        execution = nodes.get(owner_id, {})
        execution_attrs = execution.get("attributes", {})
        task_node_id = task_by_execution.get(owner_id)
        task = nodes.get(task_node_id or "", {})
        task_attrs = task.get("attributes", {})
        observations.append(
            {
                "operator_node_id": node_id,
                "operator_type": node_type,
                "worker_execution_node_id": owner_id,
                "task_node_id": task_node_id,
                "region": execution_attrs.get("region"),
                "worker_host": execution_attrs.get("worker_host"),
                "task_id": task_attrs.get("task_id"),
                "shard_id": task_attrs.get("shard_id"),
                "workers_planned": integer_or_none(properties.get("Workers Planned")),
                "workers_launched": integer_or_none(properties.get("Workers Launched")),
            }
        )
    observations.sort(
        key=lambda item: (
            str(item.get("region")),
            str(item.get("worker_host")),
            str(item.get("task_node_id")),
            str(item.get("operator_node_id")),
        )
    )
    planned = sum(item.get("workers_planned") or 0 for item in observations)
    launched = sum(item.get("workers_launched") or 0 for item in observations)
    return {
        "mechanism": "PostgreSQL parallel query below Gather or Gather Merge",
        "status": "observed" if observations else "not_observed",
        "gather_node_count": len(observations),
        "workers_planned_total": planned,
        "workers_launched_total": launched,
        "representative_gather_nodes": observations[:detail_limit],
        "details_truncated": len(observations) > detail_limit,
        "temporal_resolution": "plan_evidence_only",
        "interpretation": (
            "The trace records planned and launched parallel workers from the task "
            "plan. It does not assign separate wall-clock intervals to those processes."
        ),
    }


def task_label(attributes: Mapping[str, Any], interval: Mapping[str, Any]) -> str:
    task_id = text(attributes.get("task_id"))
    shard_id = text(attributes.get("shard_id"))
    host = text(interval.get("host")) or text(attributes.get("worker_endpoint"))
    identity = f"task {task_id}" if task_id else "Citus task"
    if shard_id:
        identity += f" / shard {shard_id}"
    return f"{identity} · {host}" if host else identity


def operator_owners(
    nodes: Mapping[str, Mapping[str, Any]], edges: list[Mapping[str, Any]]
) -> tuple[dict[str, str], set[str]]:
    children: dict[str, list[str]] = defaultdict(list)
    roots: list[tuple[str, str]] = []
    task_bound_worker_executions = {
        str(edge.get("target"))
        for edge in edges
        if edge.get("relation")
        in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
            "repartition_stage_worker_execution",
        }
    }
    for edge in edges:
        relation = str(edge.get("relation"))
        source = str(edge.get("source"))
        target = str(edge.get("target"))
        if relation == "plan_child":
            children[source].append(target)
        elif relation == "gac_plan":
            roots.append((target, "gac"))
        elif relation in {"regional_plan", "citus_internal_stage_plan"}:
            roots.append((target, source))
        elif relation == "actual_worker_plan" and source in task_bound_worker_executions:
            roots.append((target, source))
    owners: dict[str, str] = {}
    for root, owner in roots:
        stack = [root]
        while stack:
            current = stack.pop()
            if current in owners:
                continue
            if current not in nodes:
                continue
            owners[current] = owner
            stack.extend(children.get(current, []))
    return owners, {root for root, _ in roots}


def async_execution_summary(
    nodes: Mapping[str, Mapping[str, Any]],
    intervals: list[Mapping[str, Any]],
    raw_context: Any,
) -> dict[str, Any]:
    async_nodes = []
    for node_id, node in nodes.items():
        properties = node.get("attributes", {}).get("properties", {})
        if not isinstance(properties, Mapping):
            continue
        if boolean_or_none(properties.get("Async Capable")) is True:
            async_nodes.append(
                {
                    "operator_node_id": node_id,
                    "node_type": text(properties.get("Node Type")),
                    "relation": text(properties.get("Relation Name")) or None,
                    "schema": text(properties.get("Schema")) or None,
                }
            )
    regional_intervals = [item for item in intervals if item.get("kind") == "regional_execution"]
    overlaps = pairwise_overlaps(regional_intervals, require_different_region=True)
    gac = next((item for item in intervals if item.get("kind") == "gac_query"), None)
    regional_durations = [
        {
            "execution_node_id": node_id,
            "region": text(node.get("attributes", {}).get("region")) or None,
            "duration_ms": duration,
            "source": text(node.get("attributes", {}).get("timing_source")) or None,
            "wall_clock_anchor": (
                "not_used_for_cursor_result_return"
                if text(node.get("attributes", {}).get("source_remote_sql"))
                .lstrip()
                .upper()
                .startswith("DECLARE ")
                else "statement_log_completion"
            ),
        }
        for node_id, node in nodes.items()
        if node.get("kind") == "regional_execution"
        if (duration := number(node.get("attributes", {}).get("duration_ms"))) is not None
    ]
    regional_duration_sum = sum(item["duration_ms"] for item in regional_durations)
    gac_duration = float(gac["duration_ms"]) if gac is not None else None
    confirmed_clock_overlaps = [
        item
        for item in overlaps
        if item.get("confidence") == "confirmed_beyond_clock_uncertainty"
    ]
    duration_overlap_lower_bound = (
        max(regional_duration_sum - gac_duration, 0.0) if gac_duration is not None else None
    )
    context = dict(raw_context) if isinstance(raw_context, Mapping) else {}
    return {
        "planner_async_capable_operators": async_nodes,
        "planner_async_capable_count": len(async_nodes),
        "fdw_context": context,
        "clock_aligned_cross_region_overlaps": overlaps,
        "clock_aligned_cross_region_overlap_count": len(overlaps),
        "confirmed_cross_region_overlap_count": len(confirmed_clock_overlaps),
        "duration_evidence": {
            "regional_statements": regional_durations,
            "regional_duration_sum_ms": regional_duration_sum,
            "gac_duration_ms": gac_duration,
            "regional_concurrency_excess_lower_bound_ms": duration_overlap_lower_bound,
            "status": (
                "concurrency_required_by_duration_bounds"
                if duration_overlap_lower_bound is not None and duration_overlap_lower_bound > 0
                else "not_demonstrated_by_duration_bounds"
            ),
            "interpretation": (
                "If regional statement durations sum to more than the containing GAC "
                "duration, at least the excess represents concurrent regional work. "
                "This is a lower bound on concurrency, not one wall-clock interval in "
                "which every region was active."
            ),
        },
        "interpretation": (
            "Async Capable plan flags show planner eligibility. A calibrated cross-host overlap "
            "is confirmed only when it exceeds the combined clock uncertainty. The independent "
            "duration-sum lower bound can require concurrency even when exact interval placement "
            "is unavailable. Neither signal proves when the first tuple was consumed."
        ),
    }


def concurrency_summary(
    intervals: list[Mapping[str, Any]], *, overlap_detail_limit: int = 24
) -> dict[str, Any]:
    if not intervals:
        return {
            "interval_count": 0,
            "max_observed_concurrency": 0,
            "parallelism_gap": None,
            "straggler_ratio": None,
            "slowest_interval_share_of_envelope": None,
            "overlap_count": 0,
            "confirmed_overlap_count": 0,
            "representative_overlaps": [],
            "overlap_details_truncated": False,
        }
    observed = occupancy_statistics(intervals, "observed")
    definite = occupancy_statistics(intervals, "definite")
    possible = occupancy_statistics(intervals, "possible")
    idle = idle_gap_statistics(intervals)
    overlaps = pairwise_overlaps(intervals)
    durations_ms = [
        max(
            (float(item["finished_at_unix"]) - float(item["started_at_unix"])) * 1000.0,
            0.0,
        )
        for item in intervals
    ]
    median_duration_ms = statistics.median(durations_ms)
    slowest_duration_ms = max(durations_ms)
    envelope_span_ms = float(idle["envelope_span_ms"])
    parallelism_gap = (
        1.0 - observed["work_ms"] / (len(intervals) * envelope_span_ms)
        if envelope_span_ms > 0
        else None
    )
    representative = sorted(
        overlaps,
        key=lambda item: (-float(item["overlap_ms"]), item["left_interval_id"]),
    )[:overlap_detail_limit]
    return {
        "interval_count": len(intervals),
        "work_ms": observed["work_ms"],
        "busy_span_ms": observed["busy_span_ms"],
        "envelope_span_ms": idle["envelope_span_ms"],
        "parallelism_gap": (
            min(max(parallelism_gap, 0.0), 1.0) if parallelism_gap is not None else None
        ),
        "straggler_ratio": (
            slowest_duration_ms / median_duration_ms if median_duration_ms > 0 else None
        ),
        "slowest_interval_share_of_envelope": (
            slowest_duration_ms / envelope_span_ms if envelope_span_ms > 0 else None
        ),
        "average_concurrency": observed["average_concurrency"],
        "max_observed_concurrency": observed["peak_concurrency"],
        "max_definite_concurrency": definite["peak_concurrency"],
        "max_possible_concurrency": possible["peak_concurrency"],
        "overlapped_busy_ms": observed["overlapped_busy_ms"],
        "overlap_fraction_of_busy_span": observed["overlap_fraction_of_busy_span"],
        "parallel_work_fraction": observed["parallel_work_fraction"],
        "idle_gap_count": idle["idle_gap_count"],
        "idle_gap_total_ms": idle["idle_gap_total_ms"],
        "max_idle_gap_ms": idle["max_idle_gap_ms"],
        "overlap_count": len(overlaps),
        "confirmed_overlap_count": sum(
            item["confidence"] == "confirmed_beyond_clock_uncertainty" for item in overlaps
        ),
        "representative_overlaps": representative,
        "overlap_details_truncated": len(representative) < len(overlaps),
        "uncertainty_contract": (
            "definite intervals contract each endpoint by clock uncertainty; possible "
            "intervals expand each endpoint by the same bound"
        ),
        "parallelism_gap_interpretation": (
            "1 - summed interval work / (N * interval envelope). Zero means full "
            "temporal overlap; this is not CPU efficiency."
        ),
    }


def occupancy_statistics(intervals: list[Mapping[str, Any]], mode: str) -> dict[str, float | int]:
    events: list[tuple[float, int]] = []
    work_seconds = 0.0
    for item in intervals:
        start = float(item["started_at_unix"])
        finish = float(item["finished_at_unix"])
        uncertainty = float(item.get("clock_uncertainty_ms") or 0.0) / 1000.0
        if mode == "definite":
            start += uncertainty
            finish -= uncertainty
        elif mode == "possible":
            start -= uncertainty
            finish += uncertainty
        elif mode != "observed":
            raise ValueError(f"unknown occupancy mode: {mode}")
        if finish <= start:
            continue
        events.extend(((start, 1), (finish, -1)))
        work_seconds += finish - start

    active = 0
    peak = 0
    busy_seconds = 0.0
    overlap_seconds = 0.0
    previous: float | None = None
    for timestamp, delta in sorted(events, key=lambda item: (item[0], item[1])):
        if previous is not None and timestamp > previous:
            span = timestamp - previous
            if active > 0:
                busy_seconds += span
            if active > 1:
                overlap_seconds += span
        active += delta
        peak = max(peak, active)
        previous = timestamp
    return {
        "work_ms": work_seconds * 1000.0,
        "busy_span_ms": busy_seconds * 1000.0,
        "average_concurrency": work_seconds / busy_seconds if busy_seconds else 0.0,
        "peak_concurrency": peak,
        "overlapped_busy_ms": overlap_seconds * 1000.0,
        "overlap_fraction_of_busy_span": (overlap_seconds / busy_seconds if busy_seconds else 0.0),
        "parallel_work_fraction": (
            max(work_seconds - busy_seconds, 0.0) / work_seconds if work_seconds else 0.0
        ),
    }


def idle_gap_statistics(intervals: list[Mapping[str, Any]]) -> dict[str, float | int]:
    spans = sorted(
        (
            float(item["started_at_unix"]),
            float(item["finished_at_unix"]),
        )
        for item in intervals
        if float(item["finished_at_unix"]) > float(item["started_at_unix"])
    )
    if not spans:
        return {
            "envelope_span_ms": 0.0,
            "idle_gap_count": 0,
            "idle_gap_total_ms": 0.0,
            "max_idle_gap_ms": 0.0,
        }
    gaps: list[float] = []
    envelope_start = spans[0][0]
    current_finish = spans[0][1]
    for start, finish in spans[1:]:
        if start > current_finish:
            gaps.append(start - current_finish)
        current_finish = max(current_finish, finish)
    return {
        "envelope_span_ms": (current_finish - envelope_start) * 1000.0,
        "idle_gap_count": len(gaps),
        "idle_gap_total_ms": sum(gaps) * 1000.0,
        "max_idle_gap_ms": max(gaps, default=0.0) * 1000.0,
    }


def pairwise_overlaps(
    intervals: list[Mapping[str, Any]], *, require_different_region: bool = False
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    ordered = sorted(intervals, key=lambda item: float(item["started_at_unix"]))
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if float(right["started_at_unix"]) >= float(left["finished_at_unix"]):
                break
            if require_different_region and left.get("region") == right.get("region"):
                continue
            start = max(float(left["started_at_unix"]), float(right["started_at_unix"]))
            finish = min(float(left["finished_at_unix"]), float(right["finished_at_unix"]))
            if finish <= start:
                continue
            left_uncertainty = float(left.get("clock_uncertainty_ms") or 0.0)
            right_uncertainty = float(right.get("clock_uncertainty_ms") or 0.0)
            overlap_ms = (finish - start) * 1000.0
            result.append(
                {
                    "left_interval_id": left["interval_id"],
                    "right_interval_id": right["interval_id"],
                    "overlap_ms": overlap_ms,
                    "clock_uncertainty_ms": left_uncertainty + right_uncertainty,
                    "confidence": (
                        "confirmed_beyond_clock_uncertainty"
                        if overlap_ms > left_uncertainty + right_uncertainty
                        else "clock_uncertain"
                    ),
                }
            )
    return result


def temporal_coverage(
    intervals: list[Mapping[str, Any]],
    operators: list[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    execution_intervals: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    expected_regional = sum(node.get("kind") == "regional_execution" for node in nodes.values())
    task_bound_worker_ids = {
        str(item.get("worker_execution_node_id"))
        for item in intervals
        if item.get("kind")
        in {
            "citus_task_execution",
            "citus_repartition_stage_execution",
        }
    }
    total_worker_statements = sum(node.get("kind") == "worker_execution" for node in nodes.values())
    expected_tasks = sum(
        node.get("kind") == "citus_task"
        and node.get("attributes", {}).get("execution_site") != "regional_coordinator"
        for node in nodes.values()
    )
    expected_worker = len(task_bound_worker_ids)
    observed_regional = sum(item["kind"] == "regional_execution" for item in intervals)
    observed_tasks = sum(item["kind"] == "citus_task_execution" for item in intervals)
    observed_repartition_stages = sum(
        item["kind"] == "citus_repartition_stage_execution" for item in intervals
    )
    observed_worker = sum(node_id in execution_intervals for node_id in task_bound_worker_ids)
    return {
        "gac_wall_clock": any(item["kind"] == "gac_query" for item in intervals),
        "regional_wall_clock": {
            "observed": observed_regional,
            "expected": expected_regional,
        },
        "worker_wall_clock": {
            "observed": observed_worker,
            "expected": expected_worker,
            "auxiliary_statements_retained_in_graph": max(
                total_worker_statements - expected_worker, 0
            ),
            "presentation": (
                "only task-bound worker statements are projected; auxiliary "
                "auto_explain evidence remains available in the canonical graph"
            ),
        },
        "task_wall_clock": {
            "observed": observed_tasks,
            "expected": expected_tasks,
        },
        "repartition_stage_wall_clock": {
            "observed": observed_repartition_stages,
            "expected": sum(
                item.get("kind") == "citus_repartition_stage_execution" for item in intervals
            ),
        },
        "operator_timing_count": len(operators),
        "shared_timeline_status": ("available" if intervals else "unavailable"),
    }


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def text(value: Any) -> str:
    return "" if value is None else str(value)


def boolean_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "on", "yes", "1"}:
            return True
        if normalized in {"false", "off", "no", "0"}:
            return False
    return None


def integer_or_none(value: Any) -> int | None:
    parsed = number(value)
    if parsed is None:
        return None
    return int(parsed)


def alignment_uncertainty(value: Any) -> float | None:
    if not isinstance(value, Mapping) or value.get("status") not in {
        "available",
        "partial",
    }:
        return None
    return number(value.get("uncertainty_ms"))


def aligned_timestamp(value: Any, alignment: Any) -> float | None:
    result = align_timestamp(value, alignment)
    return number(result.get("normalized_at_unix")) if result is not None else None
