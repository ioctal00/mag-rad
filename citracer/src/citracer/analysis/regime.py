from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from citracer.analysis.metric_catalog import (
    DOMAINS,
    METRIC_CATALOG_VERSION,
    METRICS,
    domain_label,
    metric,
    metric_scope,
    metric_source,
)
from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SUM_SEMANTICS
from citracer.core.evidence import OutputPolicy, collection_summary, evidence_reference_summary
from citracer.core.model import index_nodes, outgoing
from citracer.core.plan_rows import effective_rows
from citracer.reconstruction.stage_identity import node_stage_id

REGIME_SCHEMA_VERSION = "citracer-regime-v1"

REPARTITION_ONLY_METRIC_IDS = frozenset(
    {
        "repartition_stage_count",
        "producer_statement_count",
        "logical_fragment_count",
        "potential_fragment_slot_count",
        "fetch_call_count",
        "fragment_copy_attempt_count",
        "unique_fragment_copy_count",
        "retry_fragment_copy_count",
        "remote_transfer_count",
        "local_transfer_count",
        "remote_fragment_fraction",
        "target_partition_count",
        "target_fanin_isf",
        "fragment_size_cv",
        "consumer_function_scan_count",
        "consumer_call_count",
        "consumer_result_binding_count",
        "unique_consumed_fragment_count",
        "orphan_fragment_count",
        "unresolved_fetch_count",
        "intermediate_lifetime",
        "repartition_transfer_bytes",
        "intermediate_materialized_bytes",
        "intermediate_materialized_bytes_per_source_row",
        "consumer_temp_blocks_per_input_row",
        "side_a_partitioned_rows",
        "side_b_partitioned_rows",
        "target_partition_input_rows",
        "repartition_map_task_count_sum",
        "repartition_merge_task_count_sum",
        "repartition_final_task_count_sum",
    }
)


@dataclass(frozen=True)
class MetricObservation:
    value: Any
    evidence_refs: tuple[str, ...]
    inputs: Mapping[str, Any] | None = None
    availability: str | None = None
    coverage: Mapping[str, Any] | None = None
    value_availability: str | None = None
    reason_code: str | None = None


def characterize_regime(
    logical: Mapping[str, Any],
    *,
    intermediate_result_graph: Mapping[str, Any] | None = None,
    instrumentation: Mapping[str, Any] | None = None,
    output_policy: OutputPolicy | None = None,
) -> dict[str, Any]:
    policy = output_policy or OutputPolicy()
    nodes = index_nodes(logical)
    edges = list(logical.get("edges", []))
    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in logical.get("nodes", []):
        by_kind[str(node.get("kind"))].append(node)
    intermediate = intermediate_result_graph or {}
    intermediate_summary = intermediate.get("summary", {})
    if not isinstance(intermediate_summary, Mapping):
        intermediate_summary = {}
    capture_quality = (instrumentation or {}).get("capture_quality", {})
    if not isinstance(capture_quality, Mapping):
        capture_quality = {}
    hook_capture_status = str(capture_quality.get("status") or "unavailable")

    gac_ops = by_kind["gac_operator"]
    regional_ops = by_kind["regional_operator"]
    tasks = by_kind["citus_task"]
    dispatches = by_kind["fdw_dispatch"]
    fdw_network_observations = by_kind["fdw_network_observation"]
    observed_fdw_network_observations = [
        node
        for node in fdw_network_observations
        if node.get("attributes", {}).get("bytes_received", {}).get("availability")
        == "observed"
    ]
    if not observed_fdw_network_observations:
        fdw_network_coverage_status = "unavailable"
    elif len(observed_fdw_network_observations) != len(fdw_network_observations) or any(
        str(node.get("attributes", {}).get("coverage", {}).get("status"))
        != "complete"
        for node in observed_fdw_network_observations
    ):
        fdw_network_coverage_status = "partial"
    else:
        fdw_network_coverage_status = "complete"
    endpoint_evidence = by_kind["worker_execution"] or [
        node
        for node in tasks
        if node.get("attributes", {}).get("execution_site") != "regional_coordinator"
    ]

    task_byte_values = [
        parse_byte_size(node.get("attributes", {}).get("tuple_data_received"))
        for node in tasks
    ]
    task_returned_bytes = (
        sum(task_byte_values)
        if tasks and all(value is not None for value in task_byte_values)
        else None
    )

    gac_root = root_operator(nodes, edges, "gac_plan")
    regional_roots = relation_targets(nodes, edges, "regional_plan")
    coordinator_task_roots = relation_targets(nodes, edges, "coordinator_task_plan")
    observed_repartition_stage_roots = relation_targets(
        nodes, edges, "citus_internal_stage_plan"
    )
    repartition_stage_roots = deduplicate_repartition_stage_roots(
        observed_repartition_stage_roots
    )
    stage_observation_count = sum(
        max(
            1,
            int(
                mapping(root.get("attributes")).get("stage_observation_count") or 1
            ),
        )
        for root in observed_repartition_stage_roots
    )
    unique_stage_count = len(repartition_stage_roots)
    deduplicated_stage_observation_count = stage_observation_count - unique_stage_count
    repartition_counts = sum_repartition_stage_counts(repartition_stage_roots)
    matched_worker_roots = matched_actual_worker_roots(nodes, edges)
    plan_children = build_plan_child_index(edges)
    matched_worker_ops_by_id = {
        str(node["id"]): node
        for root in matched_worker_roots
        for node in plan_descendants(root, nodes, edges, plan_children=plan_children)
    }
    matched_worker_ops = list(matched_worker_ops_by_id.values())

    gac_final_rows = effective_row_count(gac_root)
    gac_total_time = numeric_property(gac_root, "Actual Total Time")
    foreign_scans = [node for node in gac_ops if node_type(node) == "Foreign Scan"]
    foreign_row_values = [
        value
        for node in foreign_scans
        if (value := effective_row_count(node)) is not None
    ]
    foreign_rows = sum(foreign_row_values) if foreign_row_values else None
    foreign_row_availability = measured_collection_availability(
        expected=len(foreign_scans),
        observed=len(foreign_row_values),
        prerequisite=bool(foreign_scans),
    )
    foreign_times = [
        value
        for node in foreign_scans
        if (value := numeric_property(node, "Actual Total Time")) is not None
    ]
    fdw_timing_availability = measured_collection_availability(
        expected=len(foreign_scans),
        observed=len(foreign_times),
        prerequisite=gac_total_time is not None and gac_total_time > 0,
    )
    foreign_time_sum = sum(foreign_times) if foreign_times else None
    foreign_time_max = max(foreign_times) if foreign_times else None
    aligned_regional = aligned_regional_intervals(by_kind["regional_execution"])
    aligned_regional_complete = bool(by_kind["regional_execution"]) and len(
        aligned_regional
    ) == len(by_kind["regional_execution"])
    regional_interval_union_ms = (
        interval_union_duration_ms(aligned_regional)
        if aligned_regional_complete
        else None
    )
    regional_overlap_ms = (
        interval_overlap_duration_ms(aligned_regional)
        if aligned_regional_complete
        else None
    )
    aligned_interval_availability = (
        "complete"
        if (
            aligned_regional_complete
            and gac_total_time is not None
            and gac_total_time > 0
        )
        else "partial"
        if aligned_regional
        else "unavailable"
    )
    region_rows = [
        value
        for node in regional_roots
        if (value := effective_row_count(node)) is not None
    ]
    region_times = [
        value
        for node in regional_roots
        if (value := numeric_property(node, "Actual Total Time")) is not None
    ]
    region_rows.sort()
    region_times.sort()

    task_scan_rows: list[float] = []
    task_output_rows: list[float] = []
    input_rows_by_relation: dict[str, dict[str, Any]] = {}
    for root in matched_worker_roots:
        descendants = plan_descendants(root, nodes, edges, plan_children=plan_children)
        scans = [node for node in descendants if is_base_relation_scan(node)]
        scan_total = sum_available(effective_row_count(node) for node in scans)
        if scan_total is not None:
            task_scan_rows.append(scan_total)
        accumulate_relation_inputs(input_rows_by_relation, scans)
        output = effective_row_count(root)
        if output is not None:
            task_output_rows.append(output)
    task_scan_rows.sort()
    task_output_rows.sort()

    regional_output = sum(region_rows) if region_rows else None
    worker_input = sum(task_scan_rows) if task_scan_rows else None
    worker_join_nodes = [node for node in matched_worker_ops if is_join(node)]
    worker_aggregate_nodes = [node for node in matched_worker_ops if is_aggregate(node)]
    semantic_scope = (
        "join"
        if worker_join_nodes
        else "aggregate"
        if worker_aggregate_nodes or any(is_aggregate(node) for node in regional_ops)
        else "generic"
    )
    regional_input_to_output = ratio(worker_input, regional_output)
    drf_rows = (
        regional_input_to_output if semantic_scope == "aggregate" else None
    )
    join_flow = join_row_flow(
        matched_worker_roots,
        nodes,
        edges,
        expected_worker_join_root_count=(
            integer_value(intermediate_summary.get("worker_target_partition_count"))
            or observed_worker_target_partition_count(intermediate)
            or int(repartition_counts["final"] or 0)
        ),
        total_final_task_count=int(repartition_counts["final"] or 0),
        coordinator_target_partition_count=(
            integer_value(
                intermediate_summary.get("coordinator_target_partition_count")
            )
            or 0
        ),
    )
    region_isf = normalized_isf(region_rows)
    task_isf = normalized_isf(task_scan_rows)
    region_cv = population_cv(region_times)
    task_cv = population_cv(task_scan_rows)

    all_ops = [*gac_ops, *regional_ops, *matched_worker_ops]
    spill_nodes = [node for node in all_ops if spill_observed(node)]
    external_sort_nodes = [node for node in all_ops if external_sort_observed(node)]
    multi_batch_hash_nodes = [
        node for node in all_ops if multi_batch_hash_observed(node)
    ]
    statement_temp = statement_temp_measurements(
        gac_root,
        regional_roots,
        matched_worker_roots,
        coordinator_task_roots,
        repartition_stage_roots,
    )
    statement_written = available_measurement_values(
        statement_temp, "temp_written_blocks"
    )
    statement_read = available_measurement_values(
        statement_temp, "temp_read_blocks"
    )
    operator_written_nodes = [
        node
        for node in all_ops
        if numeric_property(node, "Temp Written Blocks") is not None
    ]
    operator_written = [
        float(numeric_property(node, "Temp Written Blocks"))
        for node in operator_written_nodes
    ]
    statement_temp_refs = [
        str(item["statement_root_node_id"]) for item in statement_temp
    ]
    intermediate_stage_sizes = [
        value
        for node in repartition_stage_roots
        if (
            value := parse_byte_size(
                node.get("attributes", {}).get("intermediate_data_size")
            )
        )
        is not None
    ]
    intermediate_size_availability = measured_collection_availability(
        expected=len(repartition_stage_roots),
        observed=len(intermediate_stage_sizes),
        prerequisite=bool(repartition_stage_roots),
    )
    repartition_nodes = [
        node
        for node in [*gac_ops, *regional_ops]
        if repartition_observed(node)
    ]
    regional_aggregate = bool(worker_aggregate_nodes) or any(
        is_aggregate(node) for node in regional_ops
    )
    gac_blocking = [node for node in gac_ops if is_blocking(node)]

    matched_tasks = int(
        logical.get("coverage", {}).get("actual_worker_plans", {}).get("matched_tasks", 0)
    )
    expected_tasks = int(
        logical.get("coverage", {}).get("actual_worker_plans", {}).get("expected_tasks", 0)
    )
    repartition_stage_workers = int(
        logical.get("coverage", {}).get("actual_worker_plans", {}).get(
            "repartition_stage_worker_plans", 0
        )
    )
    worker_evidence_complete = bool(
        (expected_tasks and matched_tasks == expected_tasks)
        or (not expected_tasks and repartition_stage_workers)
    )
    logical_coverage = logical.get("coverage", {})
    if not isinstance(logical_coverage, Mapping):
        logical_coverage = {}
    fdw_plan_coverage = mapping(logical_coverage.get("fdw_dispatch"))
    regional_plan_coverage = mapping(logical_coverage.get("regional_plan"))
    worker_plan_coverage = mapping(logical_coverage.get("actual_worker_plans"))
    gac_plan_coverage = mapping(logical_coverage.get("gac_plan"))
    expected_regional_plans = len(dispatches)
    observed_regional_plans = len(regional_roots)
    resolved_repartition_workers = int(
        worker_plan_coverage.get("resolved_repartition_worker_tasks", 0)
    )
    missing_repartition_map_tasks = int(
        worker_plan_coverage.get("missing_repartition_map_tasks", 0)
    )
    # Resolved repartition worker tasks are already counted inside
    # repartition_stage_worker_plans; subtract them so they are not expected twice.
    expected_worker_plans = (
        max(expected_tasks - resolved_repartition_workers, 0)
        + repartition_stage_workers
        + missing_repartition_map_tasks
    )
    observed_worker_plans = len(matched_worker_roots)
    expected_statement_plans = (
        (1 if gac_root is not None else 0)
        + expected_regional_plans
        + expected_worker_plans
        + len(coordinator_task_roots)
        + len(repartition_stage_roots)
    )
    observed_statement_plans = len(statement_temp)
    buffers_requested = (instrumentation or {}).get("buffers") is True
    buffer_statement_count = (
        observed_statement_plans
        if buffers_requested
        else sum(bool(item.get("buffers_available")) for item in statement_temp)
    )
    plan_capture_complete = (
        gac_plan_coverage.get("status") == "complete"
        and regional_plan_coverage.get("status") == "complete"
        and worker_plan_coverage.get("status") == "complete"
        and observed_regional_plans == expected_regional_plans
        and observed_worker_plans >= expected_worker_plans
    )
    capture_loss_excluded = hook_capture_status == "complete"
    spill_plan_status = coverage_status(
        expected_statement_plans,
        observed_statement_plans,
        prerequisite=bool(expected_statement_plans),
        force_partial=not plan_capture_complete or not capture_loss_excluded,
    )
    spill_buffer_status = coverage_status(
        expected_statement_plans,
        buffer_statement_count,
        prerequisite=bool(expected_statement_plans),
        force_partial=not plan_capture_complete or not capture_loss_excluded,
    )
    spill_coverage = {
        "status": spill_buffer_status,
        "gac_plans": coverage_component(1, int(gac_root is not None)),
        "regional_plans": coverage_component(
            expected_regional_plans, observed_regional_plans
        ),
        "worker_plans": coverage_component(
            expected_worker_plans, observed_worker_plans
        ),
        "worker_buffers": coverage_component(
            expected_worker_plans,
            sum(
                item.get("scope") == "worker"
                and (buffers_requested or bool(item.get("buffers_available")))
                for item in statement_temp
            ),
        ),
        "statement_buffers": coverage_component(
            expected_statement_plans, buffer_statement_count
        ),
        "hook_capture_status": hook_capture_status,
        "hook_loss_nodes": capture_quality.get("hook_loss_nodes", []),
        "hook_loss_unknown_nodes": capture_quality.get(
            "hook_loss_unknown_nodes", []
        ),
    }
    repartition_stage_count = integer_value(
        intermediate_summary.get("repartition_stage_count")
    )
    producer_statement_count = integer_value(
        intermediate_summary.get("producer_statement_count")
    )
    logical_fragment_count = integer_value(
        intermediate_summary.get("logical_fragment_count")
    )
    potential_fragment_slot_count = integer_value(
        intermediate_summary.get("potential_fragment_slot_count")
    )
    fetch_call_count = integer_value(intermediate_summary.get("fetch_call_count"))
    fragment_copy_attempt_count = integer_value(
        intermediate_summary.get("fragment_copy_attempt_count")
    )
    unique_fragment_copy_count = integer_value(
        intermediate_summary.get("unique_fragment_copy_count")
    )
    retry_fragment_copy_count = integer_value(
        intermediate_summary.get("retry_fragment_copy_count")
    )
    remote_transfer_count = integer_value(
        intermediate_summary.get("remote_transfer_count")
    )
    local_transfer_count = integer_value(
        intermediate_summary.get("local_transfer_count")
    )
    consumer_function_scan_count = integer_value(
        intermediate_summary.get("consumer_function_scan_count")
    )
    consumer_call_count = integer_value(
        intermediate_summary.get("consumer_call_count")
    )
    consumer_result_binding_count = integer_value(
        intermediate_summary.get("consumer_result_binding_count")
    )
    unique_consumed_fragment_count = integer_value(
        intermediate_summary.get("unique_consumed_fragment_count")
    )
    unresolved_fetch_count = integer_value(
        intermediate_summary.get("unresolved_fetch_count")
    )
    orphan_fragment_count = integer_value(
        intermediate_summary.get("orphan_fragment_count")
    )
    expected_repartition_stage_count = integer_value(
        intermediate_summary.get("expected_repartition_stage_count")
    ) or (len(repartition_stage_roots) if repartition_stage_roots else 0)
    expected_producer_statement_count = integer_value(
        intermediate_summary.get("expected_producer_statement_count")
    ) or 0
    expected_target_partition_count = integer_value(
        intermediate_summary.get("expected_target_partition_count")
    ) or 0
    classified_transfer_count = integer_value(
        intermediate_summary.get("classified_transfer_count")
    ) or 0
    classified_fragment_count = integer_value(
        intermediate_summary.get("classified_fragment_count")
    ) or 0
    target_partition_count = integer_value(
        intermediate_summary.get("target_partition_count")
    ) or 0
    fragment_size_observed_count = integer_value(
        intermediate_summary.get("fragment_size_observed_count")
    ) or 0
    lifetime_observed_count = integer_value(
        intermediate_summary.get("intermediate_lifetime_observed_count")
    ) or 0
    intermediate_result_count = integer_value(
        intermediate_summary.get("intermediate_result_count")
    ) or 0
    repartition_transfer_bytes = numeric(
        intermediate_summary.get("repartition_transfer_bytes")
    )
    repartition_transfer_byte_coverage = mapping(
        intermediate_summary.get("repartition_transfer_batch_byte_coverage")
    )
    repartition_detected = bool(
        repartition_nodes
        or repartition_stage_roots
        or (repartition_stage_count or 0) > 0
        or join_flow["side_a_partitioned_rows"] is not None
        or join_flow["side_b_partitioned_rows"] is not None
    )
    lineage_identity_complete = bool(
        repartition_detected
        and expected_repartition_stage_count > 0
        and (repartition_stage_count or 0) >= expected_repartition_stage_count
        and expected_producer_statement_count > 0
        and (producer_statement_count or 0) >= expected_producer_statement_count
        and (logical_fragment_count or 0) > 0
        and (fetch_call_count or 0) > 0
        and (fragment_copy_attempt_count or 0) > 0
        and classified_transfer_count == (fragment_copy_attempt_count or 0)
        and expected_target_partition_count > 0
        and target_partition_count >= expected_target_partition_count
        and (consumer_function_scan_count or 0) > 0
        and (consumer_result_binding_count or 0) > 0
        and unresolved_fetch_count == 0
        and orphan_fragment_count == 0
        and capture_loss_excluded
    )
    lineage_metric_status = (
        "complete"
        if lineage_identity_complete
        else "partial"
        if repartition_detected
        and any(
            value
            for value in (
                repartition_stage_count,
                producer_statement_count,
                logical_fragment_count,
                fragment_copy_attempt_count,
                consumer_function_scan_count,
            )
        )
        else "unavailable"
    )
    stage_coverage = coverage_component(
        expected_repartition_stage_count,
        repartition_stage_count or 0,
    )
    producer_coverage = coverage_component(
        expected_producer_statement_count,
        producer_statement_count or 0,
        force_partial=not capture_loss_excluded,
    )
    fragment_production_coverage = lineage_observation_coverage(
        logical_fragment_count or 0,
        complete=capture_loss_excluded,
        context={"potential_fragment_slot_count": potential_fragment_slot_count},
    )
    transfer_coverage = lineage_observation_coverage(
        fragment_copy_attempt_count or 0,
        complete=capture_loss_excluded,
        context={"fetch_call_count": fetch_call_count},
    )
    classified_transfer_coverage = lineage_observation_coverage(
        classified_transfer_count,
        complete=(
            capture_loss_excluded
            and classified_transfer_count == (fragment_copy_attempt_count or 0)
        ),
        context={"fragment_copy_attempt_count": fragment_copy_attempt_count},
    )
    classified_fragment_coverage = lineage_observation_coverage(
        classified_fragment_count,
        complete=(
            capture_loss_excluded
            and classified_fragment_count == (logical_fragment_count or 0)
        ),
        context={"logical_fragment_count": logical_fragment_count},
    )
    target_partition_coverage = coverage_component(
        expected_target_partition_count,
        target_partition_count,
        force_partial=not capture_loss_excluded,
    )
    consumer_coverage = lineage_observation_coverage(
        consumer_function_scan_count or 0,
        complete=capture_loss_excluded,
        context={"consumer_result_binding_count": consumer_result_binding_count},
    )
    fragment_consumer_coverage = lineage_observation_coverage(
        max((logical_fragment_count or 0) - (orphan_fragment_count or 0), 0),
        complete=(capture_loss_excluded and orphan_fragment_count == 0),
        context={"logical_fragment_count": logical_fragment_count},
    )
    fragment_size_coverage = lineage_observation_coverage(
        fragment_size_observed_count,
        complete=(
            capture_loss_excluded
            and fragment_size_observed_count == (logical_fragment_count or 0)
        ),
        context={"logical_fragment_count": logical_fragment_count},
    )
    lifetime_coverage = coverage_component(
        intermediate_result_count,
        lifetime_observed_count,
        force_partial=(
            not capture_loss_excluded or consumer_coverage["status"] != "complete"
        ),
    )
    target_fanin_coverage = {
        "status": combine_availability(
            target_partition_coverage["status"],
            classified_fragment_coverage["status"],
        ),
        "target_partitions": target_partition_coverage,
        "classified_fragments": classified_fragment_coverage,
    }
    task_plan_coverage_ratio = (
        matched_tasks / expected_tasks if expected_tasks > 0 else None
    )
    task_plan_coverage = coverage_component(expected_tasks, matched_tasks)

    intermediate_materialized_bytes = (
        sum(intermediate_stage_sizes) if intermediate_stage_sizes else None
    )
    intermediate_bytes_per_source_row = (
        intermediate_materialized_bytes / (worker_input + 1.0)
        if intermediate_materialized_bytes is not None and worker_input is not None
        else None
    )
    intermediate_bytes_per_source_row_coverage = {
        "status": combine_availability(
            intermediate_size_availability,
            str(worker_plan_coverage.get("status") or "unavailable"),
        ),
        "intermediate_stage_sizes": coverage_component(
            len(repartition_stage_roots), len(intermediate_stage_sizes)
        ),
        "source_worker_plans": coverage_component(
            expected_worker_plans, observed_worker_plans
        ),
    }

    consumer_worker_roots = [
        root
        for root in matched_worker_roots
        if any(
            is_intermediate_result_scan(node)
            for node in plan_descendants(root, nodes, edges, plan_children=plan_children)
        )
    ]
    consumer_temp_values = [
        value
        for root in consumer_worker_roots
        if (value := numeric_property(root, "Temp Written Blocks")) is not None
    ]
    consumer_temp_blocks = (
        sum(consumer_temp_values) if consumer_temp_values else None
    )
    consumer_input_rows = numeric(join_flow.get("target_partition_input_rows"))
    consumer_temp_blocks_per_input_row = (
        consumer_temp_blocks / (consumer_input_rows + 1.0)
        if consumer_temp_blocks is not None and consumer_input_rows is not None
        else None
    )
    consumer_temp_coverage = {
        "status": combine_availability(
            consumer_coverage["status"],
            coverage_status(
                len(consumer_worker_roots),
                len(consumer_temp_values),
                prerequisite=bool(consumer_worker_roots),
            ),
            str(join_flow.get("target_partition_availability") or "unavailable"),
        ),
        "consumer_reads": consumer_coverage,
        "consumer_statement_buffers": coverage_component(
            len(consumer_worker_roots), len(consumer_temp_values)
        ),
        "consumer_input_rows": {
            "status": str(
                join_flow.get("target_partition_availability") or "unavailable"
            )
        },
    }
    repartition_coverage = {
        "stage_identity": stage_coverage,
        "producer_statements": producer_coverage,
        "logical_fragment_production": fragment_production_coverage,
        "classified_transfers": classified_transfer_coverage,
        "classified_fragments": classified_fragment_coverage,
        "target_partitions": target_partition_coverage,
        "consumer_reads": consumer_coverage,
        "fragment_to_consumer_lineage": fragment_consumer_coverage,
        "hook_capture_status": hook_capture_status,
        "lineage_status": lineage_metric_status,
    }
    regions = sorted(
        {
            str(node.get("attributes", {}).get("region"))
            for node in by_kind["regional_execution"]
            if node.get("attributes", {}).get("region")
        }
    )

    irefs_by_kind = index_intermediate_refs(intermediate)

    def irefs(kind: str) -> list[str]:
        return list(irefs_by_kind.get(kind, ()))

    observations = {
        "fdw_dispatch_count": observation(len(dispatches), refs(dispatches)),
        "regional_execution_count": observation(
            len(regional_roots), refs(regional_roots)
        ),
        "worker_to_region_task_payload_bytes": observation(
            task_returned_bytes,
            refs(tasks),
            {
                "observed_task_count": sum(
                    value is not None for value in task_byte_values
                ),
                "expected_task_count": len(tasks),
                "boundary": "worker_to_regional_citus_coordinator",
            },
        ),
        "region_to_gac_rows": observation(
            foreign_rows,
            refs(foreign_scans),
            {
                "observed_branch_count": len(foreign_row_values),
                "expected_branch_count": len(foreign_scans),
                "boundary": "regional_coordinator_to_gac_via_postgres_fdw",
            },
            availability=foreign_row_availability,
        ),
        "region_to_gac_payload_bytes": observation(
            (
                sum(
                    int(node.get("attributes", {}).get("bytes_received", {}).get("value") or 0)
                    for node in observed_fdw_network_observations
                )
                if observed_fdw_network_observations
                else None
            ),
            refs([*foreign_scans, *dispatches, *fdw_network_observations]),
            {
                "boundary": "regional_coordinator_to_gac_via_postgres_fdw",
                "measurement_kind": "observed",
                "source": "linux_tcp_info_fdw_fetch_callback",
                "byte_semantics": (
                    "TCP application-stream bytes including PostgreSQL protocol/TLS "
                    "framing and excluding IP/TCP headers"
                ),
                "observed_branch_count": len(observed_fdw_network_observations),
                "rows_times_plan_width_proxy_used": False,
            },
            availability=fdw_network_coverage_status,
            coverage={
                "status": fdw_network_coverage_status,
                "observed_branch_count": len(observed_fdw_network_observations),
                "aggregation_scope": "postgres_fdw_branch_fetch_batches",
            },
            value_availability=(
                "observed"
                if observed_fdw_network_observations
                else "missing"
                if dispatches
                else "not_applicable"
            ),
            reason_code=(
                None
                if observed_fdw_network_observations
                else "gac_tcp_info_network_observation_missing"
                if dispatches
                else "no_fdw_boundary_in_execution"
            ),
        ),
        "fdw_inclusive_time_sum_over_root": observation(
            ratio(foreign_time_sum, gac_total_time),
            refs(foreign_scans),
            {
                "foreign_scan_inclusive_time_sum_ms": foreign_time_sum,
                "gac_root_inclusive_time_ms": gac_total_time,
                "expected_branch_count": len(foreign_scans),
                "observed_branch_count": len(foreign_times),
            },
            availability=fdw_timing_availability,
        ),
        "fdw_longest_branch_time_over_root": observation(
            ratio(foreign_time_max, gac_total_time),
            refs(foreign_scans),
            {
                "longest_foreign_scan_inclusive_time_ms": foreign_time_max,
                "gac_root_inclusive_time_ms": gac_total_time,
                "expected_branch_count": len(foreign_scans),
                "observed_branch_count": len(foreign_times),
            },
            availability=fdw_timing_availability,
        ),
        "fdw_observed_interval_union_over_root": observation(
            ratio(regional_interval_union_ms, gac_total_time),
            refs(by_kind["regional_execution"]),
            {
                "aligned_interval_union_ms": regional_interval_union_ms,
                "gac_root_inclusive_time_ms": gac_total_time,
                "expected_branch_count": len(by_kind["regional_execution"]),
                "aligned_branch_count": len(aligned_regional),
                "requires_globally_aligned_intervals": True,
            },
            availability=aligned_interval_availability,
        ),
        "fdw_observed_overlap": observation(
            regional_overlap_ms,
            refs(by_kind["regional_execution"]),
            {
                "definition": "wall time with at least two active regional intervals",
                "expected_branch_count": len(by_kind["regional_execution"]),
                "aligned_branch_count": len(aligned_regional),
                "requires_globally_aligned_intervals": True,
            },
            availability=(
                "complete"
                if aligned_regional_complete
                else "partial"
                if aligned_regional
                else "unavailable"
            ),
        ),
        "regional_input_rows": observation(
            worker_input,
            refs(matched_worker_roots),
            {
                "semantic_scope": semantic_scope,
                "included_operator_scope": "base_relation_scans_only",
                "excludes_intermediate_result_function_scans": True,
                "relation_family_count": len(input_rows_by_relation),
            },
        ),
        "regional_output_rows": observation(
            regional_output,
            refs(regional_roots),
            {"semantic_scope": semantic_scope},
        ),
        "regional_input_to_output_rows_ratio": observation(
            regional_input_to_output,
            refs([*regional_roots, *matched_worker_roots]),
            {
                "regional_input_rows": worker_input,
                "regional_output_rows": regional_output,
                "semantic_scope": semantic_scope,
                "interpretation": (
                    "generic row-flow ratio; for join scope it is not a pure "
                    "reduction factor"
                ),
            },
        ),
        "drf_rows": observation(
            drf_rows,
            refs([*regional_roots, *matched_worker_roots]),
            {
                "regional_input_rows": worker_input,
                "regional_output_rows": regional_output,
                "semantic_scope": semantic_scope,
                "required_semantic_scope": "aggregate",
                "reason": (
                    None
                    if semantic_scope == "aggregate"
                    else (
                        "DRF is withheld because join or generic inputs do not have "
                        "pure aggregation-reduction semantics"
                    )
                ),
            },
            availability=(
                "complete"
                if drf_rows is not None
                else "unavailable"
            ),
            value_availability=(
                "observed"
                if drf_rows is not None
                else "not_applicable"
                if semantic_scope != "aggregate"
                else "missing"
            ),
            reason_code=(
                None
                if drf_rows is not None
                else "semantic_scope_not_aggregate"
                if semantic_scope != "aggregate"
                else "required_row_boundary_missing"
            ),
        ),
        "join_output_rows": observation(
            join_flow["join_output_rows"],
            join_flow["evidence_refs"],
            {
                "semantic_scope": semantic_scope,
                "matched_join_root_count": join_flow["matched_join_root_count"],
                "consumer_scope": "worker_target_partitions",
                "expected_worker_join_root_count": join_flow[
                    "expected_worker_join_root_count"
                ],
                "total_final_task_count": join_flow["total_final_task_count"],
                "coordinator_target_partition_count": join_flow[
                    "coordinator_target_partition_count"
                ],
            },
            availability=join_flow["join_output_availability"],
        ),
        "regional_aggregate_observed": observation(
            regional_aggregate, refs(regional_ops)
        ),
        "gac_final_rows": observation(
            gac_final_rows, refs([gac_root] if gac_root else [])
        ),
        "gac_fanin_rows": observation(foreign_rows, refs(gac_ops, "Foreign Scan")),
        "gac_fanin_to_final_rows_ratio": observation(
            ratio(foreign_rows, gac_final_rows), refs(gac_ops)
        ),
        "gac_candidate_blocking_operator_count": observation(
            len(gac_blocking), refs(gac_blocking)
        ),
        "regional_rows_isf_normalized": observation(
            region_isf,
            refs(regional_roots),
            {"values": region_rows, "unit_count": len(region_rows)},
        ),
        "regional_time_cv": observation(region_cv, refs(regional_roots)),
        "task_scan_rows_isf_normalized": observation(
            task_isf,
            refs(matched_worker_roots),
            {"values": task_scan_rows, "unit_count": len(task_scan_rows)},
        ),
        "task_scan_rows_cv": observation(task_cv, refs(matched_worker_roots)),
        "task_plan_coverage_ratio": observation(
            task_plan_coverage_ratio,
            refs(tasks),
            {
                "matched_task_plan_count": matched_tasks,
                "expected_task_count": expected_tasks,
                "role": "projection_quality_gate_not_physical_regime_coordinate",
            },
            availability=(
                "complete" if task_plan_coverage_ratio is not None else "unavailable"
            ),
            coverage=task_plan_coverage,
        ),
        "spill_operator_count": observation(
            len(spill_nodes),
            refs(spill_nodes),
            {
                "interpretation": (
                    "operators carrying spill evidence; parent and child counters are "
                    "not summed and this is not a count of unique spill events"
                ),
            },
            availability=spill_buffer_status,
            coverage=spill_coverage,
        ),
        "statement_temp_written_blocks_max": observation(
            max(statement_written) if statement_written else None,
            statement_temp_refs,
            statement_measurement_inputs(statement_temp),
            availability=combine_availability(
                measurement_availability(statement_temp, "temp_written_blocks"),
                spill_buffer_status,
            ),
            coverage=spill_coverage,
        ),
        "statement_temp_read_blocks_max": observation(
            max(statement_read) if statement_read else None,
            statement_temp_refs,
            statement_measurement_inputs(statement_temp),
            availability=combine_availability(
                measurement_availability(statement_temp, "temp_read_blocks"),
                spill_buffer_status,
            ),
            coverage=spill_coverage,
        ),
        "statement_spill_count": observation(
            sum(
                (numeric(item.get("temp_written_blocks")) or 0) > 0
                or (numeric(item.get("temp_read_blocks")) or 0) > 0
                for item in statement_temp
            ),
            statement_temp_refs,
            statement_measurement_inputs(statement_temp),
            availability=combine_availability(
                combined_measurement_availability(
                    statement_temp,
                    ("temp_written_blocks", "temp_read_blocks"),
                ),
                spill_buffer_status,
            ),
            coverage=spill_coverage,
        ),
        "max_operator_temp_written_blocks": observation(
            max(operator_written) if operator_written else None,
            refs(operator_written_nodes),
            {
                "interpretation": (
                    "maximum reported operator value; the counter may be inclusive and "
                    "is not summed across the plan tree"
                )
            },
            availability=combine_availability(
                (
                    "complete"
                    if all_ops and len(operator_written_nodes) == len(all_ops)
                    else "partial"
                    if operator_written_nodes
                    else "unavailable"
                ),
                spill_buffer_status,
            ),
            coverage=spill_coverage,
        ),
        "external_sort_operator_count": observation(
            len(external_sort_nodes),
            refs(external_sort_nodes),
            availability=spill_plan_status,
            coverage=spill_coverage,
        ),
        "multi_batch_hash_operator_count": observation(
            len(multi_batch_hash_nodes),
            refs(multi_batch_hash_nodes),
            availability=spill_plan_status,
            coverage=spill_coverage,
        ),
        "citus_task_count": observation(len(tasks), refs(tasks)),
        "repartition_marker_count": observation(
            len(repartition_nodes), refs(repartition_nodes)
        ),
        "repartition_stage_count": observation(
            repartition_stage_count if repartition_detected else None,
            irefs("intermediate_result"),
            {"intermediate_result_graph_ref": "intermediate_result_graph"},
            availability=stage_coverage["status"],
            coverage=stage_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "producer_statement_count": observation(
            producer_statement_count if repartition_detected else None,
            irefs("intermediate_result"),
            availability=producer_coverage["status"],
            coverage=producer_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "logical_fragment_count": observation(
            logical_fragment_count if repartition_detected else None,
            irefs("produced_fragment"),
            availability=fragment_production_coverage["status"],
            coverage=fragment_production_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "potential_fragment_slot_count": observation(
            potential_fragment_slot_count if repartition_detected else None,
            refs(repartition_stage_roots),
            {
                "interpretation": (
                    "planner capacity only; not an expected non-empty artifact count"
                )
            },
            availability=stage_coverage["status"],
            coverage=stage_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "fetch_call_count": observation(
            fetch_call_count if repartition_detected else None,
            irefs("transfer_batch"),
            availability=transfer_coverage["status"],
            coverage=transfer_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "fragment_copy_attempt_count": observation(
            fragment_copy_attempt_count if repartition_detected else None,
            irefs("transfer_attempt"),
            availability=transfer_coverage["status"],
            coverage=transfer_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "unique_fragment_copy_count": observation(
            unique_fragment_copy_count if repartition_detected else None,
            irefs("transfer_attempt"),
            availability=classified_transfer_coverage["status"],
            coverage=classified_transfer_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "retry_fragment_copy_count": observation(
            retry_fragment_copy_count if repartition_detected else None,
            irefs("transfer_attempt"),
            availability=transfer_coverage["status"],
            coverage=transfer_coverage,
            value_availability=("observed" if repartition_detected else "not_applicable"),
            reason_code=(None if repartition_detected else "no_repartition_stage"),
        ),
        "remote_transfer_count": observation(
            remote_transfer_count,
            irefs("transfer_attempt"),
            availability=classified_transfer_coverage["status"],
            coverage=classified_transfer_coverage,
        ),
        "local_transfer_count": observation(
            local_transfer_count,
            irefs("transfer_attempt"),
            availability=classified_transfer_coverage["status"],
            coverage=classified_transfer_coverage,
        ),
        "remote_fragment_fraction": observation(
            numeric(intermediate_summary.get("remote_fragment_fraction")),
            irefs("transfer_attempt"),
            {
                "classified_transfer_count": intermediate_summary.get(
                    "classified_transfer_count"
                ),
                "classified_fragment_count": intermediate_summary.get(
                    "classified_fragment_count"
                ),
                "transfer_matrix_ref": "intermediate_result_graph.transfer_matrix",
            },
            availability=classified_fragment_coverage["status"],
            coverage=classified_fragment_coverage,
        ),
        "target_partition_count": observation(
            integer_value(intermediate_summary.get("target_partition_count")),
            irefs("materialized_replica"),
            availability=target_partition_coverage["status"],
            coverage=target_partition_coverage,
        ),
        "target_fanin_isf": observation(
            numeric(intermediate_summary.get("target_fanin_isf")),
            irefs("produced_fragment"),
            {
                "basis": intermediate_summary.get("target_fanin_basis"),
                "target_partition_count": intermediate_summary.get(
                    "target_partition_count"
                ),
            },
            availability=target_fanin_coverage["status"],
            coverage=target_fanin_coverage,
        ),
        "fragment_size_cv": observation(
            numeric(intermediate_summary.get("fragment_size_cv")),
            irefs("produced_fragment"),
            {
                "observed_fragment_size_count": intermediate_summary.get(
                    "fragment_size_observed_count"
                ),
                "logical_fragment_count": logical_fragment_count,
                "reason": (
                    None
                    if intermediate_summary.get("fragment_size_cv") is not None
                    else "per-fragment bytes are not directly measured"
                ),
            },
            availability=(
                "complete"
                if intermediate_summary.get("fragment_size_cv") is not None
                and fragment_size_coverage["status"] == "complete"
                else "partial"
                if intermediate_summary.get("fragment_size_cv") is not None
                else "unavailable"
            ),
            coverage=fragment_size_coverage,
            value_availability=(
                "observed"
                if intermediate_summary.get("fragment_size_cv") is not None
                else "unsupported"
                if repartition_detected
                else "not_applicable"
            ),
            reason_code=(
                None
                if intermediate_summary.get("fragment_size_cv") is not None
                else "no_per_fragment_byte_telemetry"
                if repartition_detected
                else "no_repartition_stage"
            ),
        ),
        "consumer_function_scan_count": observation(
            consumer_function_scan_count,
            irefs("consumer_read"),
            availability=consumer_coverage["status"],
            coverage=consumer_coverage,
        ),
        "consumer_call_count": observation(
            consumer_call_count,
            irefs("consumer_read"),
            availability=consumer_coverage["status"],
            coverage=consumer_coverage,
        ),
        "consumer_result_binding_count": observation(
            consumer_result_binding_count,
            irefs("consumer_read"),
            availability=consumer_coverage["status"],
            coverage=consumer_coverage,
        ),
        "unique_consumed_fragment_count": observation(
            unique_consumed_fragment_count,
            irefs("consumer_read"),
            availability=consumer_coverage["status"],
            coverage=consumer_coverage,
        ),
        "orphan_fragment_count": observation(
            orphan_fragment_count,
            irefs("produced_fragment"),
            availability=fragment_consumer_coverage["status"],
            coverage=fragment_consumer_coverage,
        ),
        "unresolved_fetch_count": observation(
            unresolved_fetch_count,
            irefs("transfer_attempt"),
            availability=classified_transfer_coverage["status"],
            coverage=classified_transfer_coverage,
        ),
        "intermediate_lifetime": observation(
            numeric(intermediate_summary.get("intermediate_lifetime_ms")),
            irefs("consumer_read"),
            {
                "observed_result_count": intermediate_summary.get(
                    "intermediate_lifetime_observed_count"
                ),
                "expected_result_count": intermediate_summary.get(
                    "intermediate_result_count"
                ),
                "definition": "producer completion to last linked consumer completion",
            },
            availability=(
                "complete"
                if intermediate_summary.get("intermediate_lifetime_ms") is not None
                and intermediate_summary.get("intermediate_lifetime_observed_count")
                == intermediate_summary.get("intermediate_result_count")
                and lifetime_coverage["status"] == "complete"
                else "partial"
                if intermediate_summary.get("intermediate_lifetime_ms") is not None
                else "unavailable"
            ),
            coverage=lifetime_coverage,
        ),
        "repartition_transfer_bytes": observation(
            repartition_transfer_bytes,
            irefs("transfer_batch"),
            {
                "boundary": "worker_to_worker_repartition_exchange",
                "semantics": CITUS_FETCH_BATCH_BYTE_SUM_SEMANTICS,
                "observed_batch_count": repartition_transfer_byte_coverage.get(
                    "observed"
                ),
                "expected_batch_count": repartition_transfer_byte_coverage.get(
                    "expected"
                ),
                "per_fragment_attribution": "not_available_for_batched_fetch",
                "stage_payload_substitution_used": False,
            },
            availability=str(
                repartition_transfer_byte_coverage.get("status") or "unavailable"
            ),
            value_availability=(
                "observed"
                if repartition_transfer_bytes is not None
                else "missing"
                if repartition_detected
                else "not_applicable"
            ),
            reason_code=(
                None
                if repartition_transfer_bytes is not None
                else "fetch_batch_bytes_not_captured"
                if repartition_detected
                else "no_repartition_stage"
            ),
        ),
        "intermediate_materialized_bytes": observation(
            intermediate_materialized_bytes,
            refs(repartition_stage_roots),
            {
                "stage_measurement_count": len(intermediate_stage_sizes),
                "expected_stage_count": len(repartition_stage_roots),
                "scope": "sum_of_retained_citus_stage_intermediate_data_sizes",
            },
            availability=intermediate_size_availability,
        ),
        "intermediate_materialized_bytes_per_source_row": observation(
            intermediate_bytes_per_source_row,
            refs([*repartition_stage_roots, *matched_worker_roots]),
            {
                "intermediate_materialized_bytes": intermediate_materialized_bytes,
                "source_rows": worker_input,
                "source_row_definition": (
                    "loop-aware effective rows from physical base-relation scans in "
                    "matched worker statements"
                ),
                "denominator_offset": 1,
            },
            availability=intermediate_bytes_per_source_row_coverage["status"],
            coverage=intermediate_bytes_per_source_row_coverage,
        ),
        "consumer_temp_blocks_per_input_row": observation(
            consumer_temp_blocks_per_input_row,
            [
                *(str(root["id"]) for root in consumer_worker_roots),
                *join_flow["side_a_partition_evidence_refs"],
                *join_flow["side_b_partition_evidence_refs"],
            ],
            {
                "consumer_statement_temp_written_blocks": consumer_temp_blocks,
                "consumer_input_rows": consumer_input_rows,
                "consumer_statement_count": len(consumer_worker_roots),
                "denominator_offset": 1,
                "temp_scope": "one root-level value per consumer statement",
            },
            availability=consumer_temp_coverage["status"],
            coverage=consumer_temp_coverage,
        ),
        "side_a_scan_rows": observation(
            join_flow["side_a_scan_rows"],
            join_flow["side_a_evidence_refs"],
            join_side_inputs(join_flow, "outer", "base_relation_scan"),
            availability=join_flow["side_a_scan_availability"],
        ),
        "side_b_scan_rows": observation(
            join_flow["side_b_scan_rows"],
            join_flow["side_b_evidence_refs"],
            join_side_inputs(join_flow, "inner", "base_relation_scan"),
            availability=join_flow["side_b_scan_availability"],
        ),
        "side_a_partitioned_rows": observation(
            join_flow["side_a_partitioned_rows"],
            join_flow["side_a_partition_evidence_refs"],
            join_side_inputs(join_flow, "outer", "read_intermediate_results"),
            availability=join_flow["side_a_partition_availability"],
        ),
        "side_b_partitioned_rows": observation(
            join_flow["side_b_partitioned_rows"],
            join_flow["side_b_partition_evidence_refs"],
            join_side_inputs(join_flow, "inner", "read_intermediate_results"),
            availability=join_flow["side_b_partition_availability"],
        ),
        "target_partition_input_rows": observation(
            join_flow["target_partition_input_rows"],
            [
                *join_flow["side_a_partition_evidence_refs"],
                *join_flow["side_b_partition_evidence_refs"],
            ],
            {
                "semantic_scope": semantic_scope,
                "source": (
                    "effective rows emitted by read_intermediate_results "
                    "Function Scan operators"
                ),
                "consumer_scope": "worker_target_partitions",
                "expected_worker_join_root_count": join_flow[
                    "expected_worker_join_root_count"
                ],
                "total_final_task_count": join_flow["total_final_task_count"],
                "coordinator_target_partition_count": join_flow[
                    "coordinator_target_partition_count"
                ],
                "side_a_partitioned_rows": join_flow["side_a_partitioned_rows"],
                "side_b_partitioned_rows": join_flow["side_b_partitioned_rows"],
            },
            availability=join_flow["target_partition_availability"],
        ),
        "repartition_map_task_count_sum": observation(
            repartition_counts["map"],
            refs(repartition_stage_roots),
            {
                "aggregation_unit": "unique_canonical_citus_stage",
                "observed_stage_plan_count": stage_observation_count,
                "unique_stage_count": unique_stage_count,
                "deduplicated_stage_observation_count": (
                    deduplicated_stage_observation_count
                ),
            },
        ),
        "repartition_merge_task_count_sum": observation(
            repartition_counts["merge"],
            refs(repartition_stage_roots),
            {
                "aggregation_unit": "unique_canonical_citus_stage",
                "observed_stage_plan_count": stage_observation_count,
                "unique_stage_count": unique_stage_count,
                "deduplicated_stage_observation_count": (
                    deduplicated_stage_observation_count
                ),
            },
        ),
        "repartition_final_task_count_sum": observation(
            repartition_counts["final"],
            refs(repartition_stage_roots),
            {
                "aggregation_unit": "unique_canonical_citus_stage",
                "observed_stage_plan_count": stage_observation_count,
                "unique_stage_count": unique_stage_count,
                "deduplicated_stage_observation_count": (
                    deduplicated_stage_observation_count
                ),
            },
        ),
        "distinct_worker_endpoint_count": observation(
            len(
                {
                    str(node.get("attributes", {}).get("worker_endpoint"))
                    for node in endpoint_evidence
                    if node.get("attributes", {}).get("worker_endpoint")
                }
            ),
            refs(endpoint_evidence),
        ),
    }
    if not repartition_detected:
        for metric_id in REPARTITION_ONLY_METRIC_IDS:
            current = observations[metric_id]
            observations[metric_id] = MetricObservation(
                value=None,
                evidence_refs=current.evidence_refs,
                inputs=current.inputs,
                availability=current.availability,
                coverage=current.coverage,
                value_availability="not_applicable",
                reason_code="no_repartition_stage",
            )
    domain_states = {
        "remote_fdw_path": (
            "complete"
            if dispatches
            and int(fdw_plan_coverage.get("matched") or 0) == len(dispatches)
            and int(fdw_plan_coverage.get("ambiguous") or 0) == 0
            and len(regional_roots) == len(dispatches)
            else "partial"
            if dispatches or regional_roots
            else "unavailable",
            ["cross_region_fan_in"]
            if len(regions) > 1
            else ["single_region_remote_path"],
        ),
        "regional_reduction": (
            "complete"
            if regional_output is not None
            and worker_input is not None
            and regional_plan_coverage.get("status") == "complete"
            and worker_plan_coverage.get("status") == "complete"
            else "partial"
            if regional_output is not None or worker_input is not None
            else "unavailable",
            ["regional_reduction_present"]
            if semantic_scope == "aggregate" and drf_rows not in (None, 0, 1)
            else [],
        ),
        "gac_finalization": (
            "complete" if gac_root is not None else "unavailable",
            ["gac_blocking_finalization"] if gac_blocking else [],
        ),
        "imbalance": (
            "complete" if worker_evidence_complete and task_scan_rows else "partial",
            ["task_row_distribution_observed"] if task_scan_rows else [],
        ),
        "disk_spill": (
            spill_buffer_status,
            ["spill_observed"]
            if spill_nodes
            else ["spill_not_observed_in_parsed_plans"],
        ),
        "repartition_locality": (
            (
                lineage_metric_status
                if repartition_detected
                else "complete"
                if regional_plan_coverage.get("status") == "complete"
                and hook_capture_status == "complete"
                else "partial"
                if regional_ops
                else "unavailable"
            ),
            ["repartition_observed"]
            if repartition_nodes
            else ["repartition_not_observed"],
        ),
    }
    domain_coverages = {
        "remote_fdw_path": {
            "dispatch_to_regional_root": coverage_component(
                len(dispatches), int(fdw_plan_coverage.get("matched") or 0)
            ),
            "ambiguous_dispatches": int(fdw_plan_coverage.get("ambiguous") or 0),
        },
        "regional_reduction": {
            "regional_plans": coverage_component(
                expected_regional_plans, observed_regional_plans
            ),
            "worker_plans": coverage_component(
                expected_worker_plans, observed_worker_plans
            ),
        },
        "gac_finalization": {
            "gac_plans": coverage_component(1, int(gac_root is not None))
        },
        "imbalance": {
            "worker_plans": coverage_component(expected_tasks, matched_tasks)
        },
        "disk_spill": spill_coverage,
        "repartition_locality": repartition_coverage,
    }
    trace_entity_id = next(
        (str(node["id"]) for node in by_kind["trace"]),
        "trace:unavailable",
    )
    domains = build_domains(
        observations,
        domain_states,
        domain_coverages,
        policy,
        entity_id=trace_entity_id,
    )
    return {
        "schema_version": REGIME_SCHEMA_VERSION,
        "metric_catalog_version": METRIC_CATALOG_VERSION,
        "scope": "single_execution_post_execution_characterization",
        "row_flow_semantics": {
            "semantic_scope": semantic_scope,
            "regional_input_definition": (
                "loop-aware effective rows from physical base-relation scans"
            ),
            "regional_output_definition": "loop-aware effective rows from regional plan roots",
            "drf_available": drf_rows is not None,
            "join_side_assignment": (
                "PostgreSQL plan child 0 = side A/outer; "
                "child 1 = side B/inner"
            ),
        },
        "regional_input_breakdown": sorted(
            summarize_relation_inputs(input_rows_by_relation.values(), policy),
            key=lambda item: item["relation_family"],
        ),
        "statement_resource_measurements": statement_temp,
        "domains": domains,
        "interpretation": {
            "domain_scores": "not_defined",
            "cross_domain_ranking": "not_supported",
            "ambient_host_metrics_used": False,
            "repetitions_required": False,
            "note": "Values characterize observed structure; they do not prove root cause.",
        },
    }


def observation(
    value: Any,
    evidence_refs: Iterable[str],
    inputs: Mapping[str, Any] | None = None,
    availability: str | None = None,
    coverage: Mapping[str, Any] | None = None,
    value_availability: str | None = None,
    reason_code: str | None = None,
) -> MetricObservation:
    return MetricObservation(
        value,
        tuple(evidence_refs),
        inputs,
        availability,
        coverage,
        value_availability,
        reason_code,
    )


def build_domains(
    observations: Mapping[str, MetricObservation],
    domain_states: Mapping[str, tuple[str, list[str]]],
    domain_coverages: Mapping[str, Mapping[str, Any]],
    policy: OutputPolicy,
    *,
    entity_id: str,
) -> list[dict[str, Any]]:
    missing = sorted({item.metric_id for item in METRICS} - set(observations))
    unknown = sorted(set(observations) - {item.metric_id for item in METRICS})
    if missing or unknown:
        raise ValueError(
            f"metric observations do not match the catalog; missing={missing}, unknown={unknown}"
        )
    metrics_by_domain = {
        domain_spec.domain_id: [
            item for item in METRICS if item.domain_id == domain_spec.domain_id
        ]
        for domain_spec in DOMAINS
    }
    return [
        domain(
            domain_spec.domain_id,
            domain_states[domain_spec.domain_id][0],
            [
                signal(
                    spec.metric_id,
                    observations[spec.metric_id].value,
                    list(observations[spec.metric_id].evidence_refs),
                    entity_id=entity_id,
                    inputs=observations[spec.metric_id].inputs,
                    availability=observations[spec.metric_id].availability,
                    coverage=observations[spec.metric_id].coverage,
                    value_availability=observations[
                        spec.metric_id
                    ].value_availability,
                    reason_code=observations[spec.metric_id].reason_code,
                    policy=policy,
                )
                for spec in metrics_by_domain[domain_spec.domain_id]
            ],
            domain_states[domain_spec.domain_id][1],
            domain_coverages[domain_spec.domain_id],
        )
        for domain_spec in DOMAINS
    ]


def domain(
    domain_id: str,
    evidence_status: str,
    signals: list[dict[str, Any]],
    patterns: list[str],
    coverage: Mapping[str, Any],
) -> dict[str, Any]:
    available = sum(item["availability"] == "observed" for item in signals)
    return {
        "domain_id": domain_id,
        "name": domain_label(domain_id),
        "evidence_status": evidence_status,
        "available_signal_count": available,
        "signal_count": len(signals),
        "patterns": patterns,
        "coverage": dict(coverage),
        "signals": signals,
    }


def signal(
    name: str,
    value: Any,
    evidence_refs: list[str],
    *,
    entity_id: str,
    inputs: Mapping[str, Any] | None = None,
    availability: str | None = None,
    coverage: Mapping[str, Any] | None = None,
    value_availability: str | None = None,
    reason_code: str | None = None,
    policy: OutputPolicy | None = None,
) -> dict[str, Any]:
    spec = metric(name)
    resolved_coverage = availability or (
        "complete" if value is not None else "unavailable"
    )
    resolved_value_availability = value_availability or (
        "observed" if value is not None else "missing"
    )
    return {
        "metric_id": name,
        "name": name,
        "label": spec.label,
        "value": finite_value(value),
        "unit": spec.unit,
        "entity_id": entity_id,
        "scope": metric_scope(name),
        "time_window": {
            "kind": "whole_execution",
            "timeline_ref": "temporal_execution_view",
        },
        "evidence_kind": spec.evidence_kind,
        "measurement_kind": spec.measurement_kind,
        "attribution": spec.attribution,
        "source": metric_source(name),
        "uncertainty": {
            "status": "not_quantified",
            "basis": "post_execution_plan_and_task_evidence",
        },
        "availability": resolved_value_availability,
        "reason_code": reason_code,
        "status": resolved_value_availability,
        "formula": spec.formula,
        "inputs": dict(inputs or {}),
        "coverage": dict(
            coverage
            or {
                "status": resolved_coverage,
                "interpretation": "coverage derived from metric prerequisites",
            }
        ),
        **evidence_reference_summary(evidence_refs, policy or OutputPolicy()),
    }


def root_operator(
    nodes: Mapping[str, Mapping[str, Any]], edges: list[Mapping[str, Any]], relation: str
) -> Mapping[str, Any] | None:
    for edge in edges:
        if edge.get("relation") == relation:
            return nodes.get(str(edge["target"]))
    return None


def relation_targets(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    relation: str,
) -> list[Mapping[str, Any]]:
    return [
        nodes[str(edge["target"])]
        for edge in edges
        if edge.get("relation") == relation and str(edge["target"]) in nodes
    ]


def matched_actual_worker_roots(
    nodes: Mapping[str, Mapping[str, Any]], edges: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    matched_executions = {
        str(edge["target"])
        for edge in edges
        if edge.get("relation") in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
            "repartition_stage_worker_execution",
        }
    }
    roots = []
    for edge in edges:
        if (
            edge.get("relation") != "actual_worker_plan"
            or str(edge["source"]) not in matched_executions
        ):
            continue
        target = nodes.get(str(edge["target"]))
        if target is not None:
            roots.append(target)
    return roots


def build_plan_child_index(
    edges: list[Mapping[str, Any]],
) -> dict[str, list[str]]:
    children: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.get("relation") == "plan_child":
            children[str(edge["source"])].append(str(edge["target"]))
    for targets in children.values():
        targets.sort()
    return children


def plan_descendants(
    root: Mapping[str, Any],
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    *,
    plan_children: Mapping[str, list[str]] | None = None,
) -> list[Mapping[str, Any]]:
    children = (
        plan_children if plan_children is not None else build_plan_child_index(edges)
    )
    result: list[Mapping[str, Any]] = []
    stack = [str(root["id"])]
    while stack:
        node_id = stack.pop()
        node = nodes.get(node_id)
        if node is None:
            continue
        result.append(node)
        child_ids = children.get(node_id)
        if child_ids:
            stack.extend(child_ids)
    return result


def properties(node: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if node is None:
        return {}
    value = node.get("attributes", {}).get("properties", {})
    return value if isinstance(value, Mapping) else {}


def node_type(node: Mapping[str, Any] | None) -> str:
    return str(properties(node).get("Node Type") or "")


def sum_repartition_stage_counts(
    stage_roots: list[Mapping[str, Any]],
) -> dict[str, float | None]:
    totals = {"map": 0.0, "merge": 0.0, "final": 0.0}
    observed = False
    for root in deduplicate_repartition_stage_roots(stage_roots):
        distributed = properties(root).get("Distributed Query")
        if not isinstance(distributed, Mapping):
            continue
        job = distributed.get("Job")
        if not isinstance(job, Mapping):
            continue
        dependent = job.get("Dependent Jobs")
        if not isinstance(dependent, list):
            continue
        for item in dependent:
            if not isinstance(item, Mapping):
                continue
            map_count = numeric(item.get("Map Task Count"))
            merge_count = numeric(item.get("Merge Task Count"))
            if map_count is not None:
                totals["map"] += map_count
                observed = True
            if merge_count is not None:
                totals["merge"] += merge_count
                observed = True
        final_count = numeric(job.get("Task Count"))
        if final_count is not None:
            totals["final"] += final_count
            observed = True
    return totals if observed else {"map": None, "merge": None, "final": None}


def deduplicate_repartition_stage_roots(
    stage_roots: Iterable[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Retain one plan observation for each canonical Citus stage."""
    unique: dict[str, Mapping[str, Any]] = {}
    for root in stage_roots:
        stage_id = node_stage_id(root)
        current = unique.get(stage_id)
        if current is None or stage_root_quality(root) > stage_root_quality(current):
            unique[stage_id] = root
    return [unique[stage_id] for stage_id in sorted(unique)]


def stage_root_quality(root: Mapping[str, Any]) -> tuple[int, int, str]:
    """Prefer the observation with more planner counts, then more properties."""
    distributed = properties(root).get("Distributed Query")
    count_fields = 0
    if isinstance(distributed, Mapping):
        stack: list[Any] = [distributed]
        while stack:
            value = stack.pop()
            if isinstance(value, Mapping):
                count_fields += sum(
                    1
                    for key, nested in value.items()
                    if key in {"Task Count", "Map Task Count", "Merge Task Count"}
                    and numeric(nested) is not None
                )
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    return (count_fields, len(properties(root)), str(root.get("id") or ""))


def numeric_property(node: Mapping[str, Any] | None, key: str) -> float | None:
    return numeric(properties(node).get(key))


def effective_row_count(node: Mapping[str, Any] | None) -> float | None:
    return effective_rows(properties(node))


def numeric(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def sum_available(values: Iterable[float | None]) -> float | None:
    available = [value for value in values if value is not None]
    return sum(available) if available else None


def parse_byte_size(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    match = re.fullmatch(
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*(bytes?|b|kb|kib|mb|mib|gb|gib)\s*",
        str(value),
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    multipliers = {
        "b": 1,
        "byte": 1,
        "bytes": 1,
        "kb": 1024,
        "kib": 1024,
        "mb": 1024**2,
        "mib": 1024**2,
        "gb": 1024**3,
        "gib": 1024**3,
    }
    return float(match.group(1)) * multipliers[match.group(2).lower()]


def normalized_isf(values: list[float]) -> float | None:
    """Normalize max/mean imbalance to [0, 1] for N observed units."""
    if not values:
        return None
    if len(values) == 1:
        return 0.0
    mean = statistics.fmean(values)
    if mean == 0:
        return 0.0 if max(values) == 0 else None
    raw_isf = max(values) / mean
    return max(0.0, min(1.0, (raw_isf - 1.0) / (len(values) - 1.0)))


def population_cv(values: list[float]) -> float | None:
    if not values:
        return None
    mean = statistics.fmean(values)
    if mean == 0:
        return 0.0 if all(value == 0 for value in values) else None
    return statistics.pstdev(values) / mean


def is_scan(node: Mapping[str, Any]) -> bool:
    return "Scan" in node_type(node)


def is_base_relation_scan(node: Mapping[str, Any]) -> bool:
    """Return true only for scans that directly read a physical relation."""
    relation = properties(node).get("Relation Name")
    return bool(relation) and "Scan" in node_type(node) and node_type(node) not in {
        "Function Scan",
        "Subquery Scan",
        "CTE Scan",
        "WorkTable Scan",
        "Named Tuplestore Scan",
        "Values Scan",
    }


def is_aggregate(node: Mapping[str, Any]) -> bool:
    return "Aggregate" in node_type(node)


def is_join(node: Mapping[str, Any]) -> bool:
    return "Join" in node_type(node) or node_type(node) == "Nested Loop"


def is_intermediate_result_scan(node: Mapping[str, Any]) -> bool:
    props = properties(node)
    function_name = str(props.get("Function Name") or "").lower()
    return node_type(node) == "Function Scan" and function_name == "read_intermediate_results"


def relation_family_name(node: Mapping[str, Any]) -> tuple[str, str] | None:
    props = properties(node)
    relation = str(props.get("Relation Name") or "").strip()
    if not relation:
        return None
    schema = str(props.get("Schema") or "").strip()
    qualified = f"{schema}.{relation}" if schema else relation
    family_relation = re.sub(r"_\d+$", "", relation)
    family = f"{schema}.{family_relation}" if schema else family_relation
    return family, qualified


def accumulate_relation_inputs(
    target: dict[str, dict[str, Any]], scans: Iterable[Mapping[str, Any]]
) -> None:
    for node in scans:
        identity = relation_family_name(node)
        rows = effective_row_count(node)
        if identity is None or rows is None:
            continue
        family, physical_relation = identity
        item = target.setdefault(
            family,
            {
                "relation_family": family,
                "physical_relations": [],
                "effective_rows_total": 0.0,
                "operator_count": 0,
                "evidence_refs": [],
                "row_accounting": "Actual Rows multiplied by Actual Loops",
            },
        )
        if physical_relation not in item["physical_relations"]:
            item["physical_relations"].append(physical_relation)
            item["physical_relations"].sort()
        item["effective_rows_total"] += rows
        item["operator_count"] += 1
        item["evidence_refs"].append(str(node["id"]))


def summarize_relation_inputs(
    items: Iterable[Mapping[str, Any]], policy: OutputPolicy
) -> list[dict[str, Any]]:
    result = []
    for item in items:
        physical = collection_summary(item.get("physical_relations", []), policy)
        references = evidence_reference_summary(item.get("evidence_refs", []), policy)
        result.append(
            {
                key: value
                for key, value in item.items()
                if key not in {"physical_relations", "evidence_refs"}
            }
            | {
                "physical_relations": physical["items"],
                "physical_relation_count": physical["item_count"],
                "physical_relations_sha256": physical["items_sha256"],
                "physical_relations_truncated": physical["items_truncated"],
                **references,
            }
        )
    return result


def direct_plan_children(
    root: Mapping[str, Any],
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    child_edges = sorted(
        (
            edge
            for edge in edges
            if edge.get("relation") == "plan_child"
            and str(edge.get("source")) == str(root.get("id"))
        ),
        key=lambda edge: int(edge.get("attributes", {}).get("child_index", 0)),
    )
    return [
        nodes[str(edge["target"])]
        for edge in child_edges
        if str(edge.get("target")) in nodes
    ]


def collection_availability(expected: int, observed: int) -> str:
    if expected <= 0 or observed <= 0:
        return "unavailable"
    return "complete" if observed == expected else "partial"


def observed_worker_target_partition_count(
    intermediate_graph: Mapping[str, Any],
) -> int:
    nodes = [
        node
        for node in intermediate_graph.get("nodes", [])
        if isinstance(node, Mapping)
    ]
    role_by_fetch_call = {
        str(mapping(node.get("attributes")).get("fetch_call_id") or ""): str(
            mapping(node.get("attributes")).get("target_node_role") or "worker"
        )
        for node in nodes
        if node.get("kind") == "transfer_batch"
        and mapping(node.get("attributes")).get("fetch_call_id")
    }
    partitions = set()
    for node in nodes:
        if node.get("kind") != "transfer_attempt":
            continue
        attributes = mapping(node.get("attributes"))
        role = str(
            attributes.get("target_node_role")
            or role_by_fetch_call.get(str(attributes.get("fetch_call_id") or ""))
            or "worker"
        )
        destination = integer_value(attributes.get("destination_partition_id"))
        target = str(attributes.get("target_node_id") or "")
        if role == "worker" and destination is not None and target:
            partitions.add((str(attributes.get("region") or ""), target, destination))
    return len(partitions)


def join_row_flow(
    worker_roots: list[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    *,
    expected_worker_join_root_count: int = 0,
    total_final_task_count: int = 0,
    coordinator_target_partition_count: int = 0,
) -> dict[str, Any]:
    join_roots = [root for root in worker_roots if is_join(root)]
    join_outputs: list[float] = []
    side_scan_values: list[list[float]] = [[], []]
    side_scan_refs: list[list[str]] = [[], []]
    side_partition_values: list[list[float]] = [[], []]
    side_partition_refs: list[list[str]] = [[], []]
    complete_binary_roots = 0

    plan_children = build_plan_child_index(edges)
    for root in join_roots:
        output = effective_row_count(root)
        if output is not None:
            join_outputs.append(output)
        children = direct_plan_children(root, nodes, edges)
        if len(children) < 2:
            continue
        complete_binary_roots += 1
        for side, child in enumerate(children[:2]):
            descendants = plan_descendants(child, nodes, edges, plan_children=plan_children)
            base_scans = [node for node in descendants if is_base_relation_scan(node)]
            scan_rows = sum_available(effective_row_count(node) for node in base_scans)
            if scan_rows is not None:
                side_scan_values[side].append(scan_rows)
                side_scan_refs[side].extend(str(node["id"]) for node in base_scans)

            readers = [node for node in descendants if is_intermediate_result_scan(node)]
            partition_rows = sum_available(
                effective_row_count(node) for node in readers
            )
            if partition_rows is not None:
                side_partition_values[side].append(partition_rows)
                side_partition_refs[side].extend(str(node["id"]) for node in readers)

    expected_roots = expected_worker_join_root_count or len(join_roots)
    expected_sides = expected_roots
    side_a_partition_availability = collection_availability(
        expected_sides, len(side_partition_values[0])
    )
    side_b_partition_availability = collection_availability(
        expected_sides, len(side_partition_values[1])
    )
    side_a_partitioned = sum(side_partition_values[0]) if side_partition_values[0] else None
    side_b_partitioned = sum(side_partition_values[1]) if side_partition_values[1] else None
    partition_values = [side_a_partitioned, side_b_partitioned]
    available_partition_sides = sum(value is not None for value in partition_values)
    return {
        "matched_join_root_count": len(join_roots),
        "expected_worker_join_root_count": expected_roots,
        "total_final_task_count": total_final_task_count or expected_roots,
        "coordinator_target_partition_count": coordinator_target_partition_count,
        "binary_join_root_count": complete_binary_roots,
        "join_output_rows": sum(join_outputs) if join_outputs else None,
        "join_output_availability": collection_availability(
            expected_roots, len(join_outputs)
        ),
        "side_a_scan_rows": sum(side_scan_values[0]) if side_scan_values[0] else None,
        "side_b_scan_rows": sum(side_scan_values[1]) if side_scan_values[1] else None,
        "side_a_scan_availability": collection_availability(
            expected_sides, len(side_scan_values[0])
        ),
        "side_b_scan_availability": collection_availability(
            expected_sides, len(side_scan_values[1])
        ),
        "side_a_partitioned_rows": side_a_partitioned,
        "side_b_partitioned_rows": side_b_partitioned,
        "target_partition_input_rows": (
            sum(value for value in partition_values if value is not None)
            if available_partition_sides
            else None
        ),
        "side_a_partition_availability": side_a_partition_availability,
        "side_b_partition_availability": side_b_partition_availability,
        "target_partition_availability": (
            "complete"
            if side_a_partition_availability == "complete"
            and side_b_partition_availability == "complete"
            else "partial"
            if available_partition_sides
            else "unavailable"
        ),
        "evidence_refs": [str(root["id"]) for root in join_roots],
        "side_a_evidence_refs": side_scan_refs[0],
        "side_b_evidence_refs": side_scan_refs[1],
        "side_a_partition_evidence_refs": side_partition_refs[0],
        "side_b_partition_evidence_refs": side_partition_refs[1],
    }


def join_side_inputs(
    flow: Mapping[str, Any], plan_role: str, evidence_source: str
) -> dict[str, Any]:
    return {
        "semantic_scope": (
            "join" if flow["matched_join_root_count"] else "not_applicable"
        ),
        "plan_role": plan_role,
        "side_assignment": "PostgreSQL plan child order",
        "evidence_source": evidence_source,
        "binary_join_root_count": flow["binary_join_root_count"],
        "consumer_scope": "worker_target_partitions",
        "expected_worker_join_root_count": flow["expected_worker_join_root_count"],
        "total_final_task_count": flow["total_final_task_count"],
        "coordinator_target_partition_count": flow[
            "coordinator_target_partition_count"
        ],
    }


def is_blocking(node: Mapping[str, Any]) -> bool:
    kind = node_type(node)
    return any(token in kind for token in ("Aggregate", "Sort", "WindowAgg", "Materialize"))


def spill_observed(node: Mapping[str, Any]) -> bool:
    props = properties(node)
    if (numeric_property(node, "Temp Read Blocks") or 0) > 0:
        return True
    if (numeric_property(node, "Temp Written Blocks") or 0) > 0:
        return True
    if (numeric_property(node, "Hash Batches") or numeric_property(node, "Batches") or 1) > 1:
        return True
    method = str(props.get("Sort Method") or "").lower()
    return "external" in method or "disk" in method


def external_sort_observed(node: Mapping[str, Any]) -> bool:
    method = str(properties(node).get("Sort Method") or "").lower()
    return "external" in method or "disk" in method


def multi_batch_hash_observed(node: Mapping[str, Any]) -> bool:
    batches = numeric_property(node, "Hash Batches")
    if batches is None:
        batches = numeric_property(node, "Batches")
    return batches is not None and batches > 1


def statement_temp_measurements(
    gac_root: Mapping[str, Any] | None,
    regional_roots: Iterable[Mapping[str, Any]],
    worker_roots: Iterable[Mapping[str, Any]],
    coordinator_task_roots: Iterable[Mapping[str, Any]] = (),
    internal_stage_roots: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    # Citus internal stage plans (distributed subplans, repartition and
    # intermediate-result materialization) are separate statements on the
    # regional coordinator; their root temp counters are not inside the outer root.
    roots = [
        *(("gac", node) for node in ([gac_root] if gac_root else [])),
        *(("regional", node) for node in regional_roots),
        *(("coordinator_stage", node) for node in internal_stage_roots),
        *(("worker", node) for node in worker_roots),
        *(("coordinator_task", node) for node in coordinator_task_roots),
    ]
    seen: set[str] = set()
    result = []
    for scope, node in roots:
        node_id = str(node.get("id") or "")
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        result.append(
            {
                "measurement_id": f"statement-resource:{node_id}",
                "statement_root_node_id": node_id,
                "scope": scope,
                "node_type": node_type(node),
                "region": node.get("attributes", {}).get("region"),
                "worker_endpoint": node.get("attributes", {}).get(
                    "worker_endpoint"
                ),
                "worker_pid": node.get("attributes", {}).get("worker_pid"),
                "temp_written_blocks": numeric_property(
                    node, "Temp Written Blocks"
                ),
                "temp_read_blocks": numeric_property(node, "Temp Read Blocks"),
                "buffers_available": any(
                    properties(node).get(key) is not None
                    for key in (
                        "Shared Hit Blocks",
                        "Shared Read Blocks",
                        "Shared Dirtied Blocks",
                        "Shared Written Blocks",
                        "Local Hit Blocks",
                        "Local Read Blocks",
                        "Temp Read Blocks",
                        "Temp Written Blocks",
                    )
                ),
                "evidence_kind": "observed_plan_root",
            }
        )
    return result


def statement_measurement_inputs(
    measurements: list[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "statement_resource_measurements_ref": (
            "regime_characterization.statement_resource_measurements"
        ),
        "statement_count": len(measurements),
    }


def available_measurement_values(
    measurements: Iterable[Mapping[str, Any]], key: str
) -> list[float]:
    return [
        value
        for item in measurements
        if (value := numeric(item.get(key))) is not None
    ]


def measurement_availability(
    measurements: list[Mapping[str, Any]], key: str
) -> str:
    observed = sum(numeric(item.get(key)) is not None for item in measurements)
    if observed == len(measurements) and measurements:
        return "complete"
    return "partial" if observed else "unavailable"


def combined_measurement_availability(
    measurements: list[Mapping[str, Any]], keys: tuple[str, ...]
) -> str:
    complete = sum(
        all(numeric(item.get(key)) is not None for key in keys)
        for item in measurements
    )
    any_observed = any(
        numeric(item.get(key)) is not None
        for item in measurements
        for key in keys
    )
    if complete == len(measurements) and measurements:
        return "complete"
    return "partial" if any_observed else "unavailable"


def measured_collection_availability(
    *, expected: int, observed: int, prerequisite: bool
) -> str:
    if not prerequisite or expected == 0:
        return "unavailable"
    if observed == expected:
        return "complete"
    return "partial" if observed else "unavailable"


def aligned_regional_intervals(
    executions: Iterable[Mapping[str, Any]],
) -> list[tuple[float, float]]:
    result = []
    for node in executions:
        attributes = node.get("attributes", {})
        start = numeric(attributes.get("normalized_started_at_unix"))
        finish = numeric(attributes.get("normalized_finished_at_unix"))
        if start is None or finish is None or finish < start:
            continue
        result.append((start, finish))
    return sorted(result)


def interval_union_duration_ms(intervals: Iterable[tuple[float, float]]) -> float:
    ordered = sorted(intervals)
    if not ordered:
        return 0.0
    total = 0.0
    current_start, current_finish = ordered[0]
    for start, finish in ordered[1:]:
        if start <= current_finish:
            current_finish = max(current_finish, finish)
            continue
        total += current_finish - current_start
        current_start, current_finish = start, finish
    total += current_finish - current_start
    return total * 1000.0


def interval_overlap_duration_ms(intervals: Iterable[tuple[float, float]]) -> float:
    events = []
    for start, finish in intervals:
        events.append((start, 1))
        events.append((finish, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    active = 0
    previous: float | None = None
    overlap = 0.0
    for timestamp, delta in events:
        if previous is not None and active >= 2:
            overlap += timestamp - previous
        active += delta
        previous = timestamp
    return overlap * 1000.0


def repartition_observed(node: Mapping[str, Any]) -> bool:
    text = repr(properties(node)).lower()
    return bool(re.search(r"mapmerge|repartition", text))


def refs(
    nodes: Iterable[Mapping[str, Any] | None],
    node_type_filter: str | None = None,
) -> list[str]:
    result = []
    for node in nodes:
        if node is None:
            continue
        if node_type_filter and node_type(node) != node_type_filter:
            continue
        result.append(str(node["id"]))
    return result


def index_intermediate_refs(graph: Mapping[str, Any]) -> dict[str, list[str]]:
    by_kind: dict[str, list[str]] = defaultdict(list)
    for node in graph.get("nodes", []):
        if type(node) is dict or isinstance(node, Mapping):
            kind = node.get("kind")
            node_id = node.get("id")
            if kind and node_id:
                by_kind[str(kind)].append(str(node_id))
    return by_kind


def intermediate_refs(graph: Mapping[str, Any], kind: str) -> list[str]:
    return [
        str(node.get("id"))
        for node in graph.get("nodes", [])
        if (type(node) is dict or isinstance(node, Mapping))
        and node.get("kind") == kind
        and node.get("id")
    ]


def coverage_component(
    expected: int,
    observed: int,
    *,
    force_partial: bool = False,
) -> dict[str, Any]:
    expected = max(int(expected), 0)
    observed = max(int(observed), 0)
    return {
        "expected": expected,
        "observed": observed,
        "status": coverage_status(
            expected,
            observed,
            prerequisite=expected > 0,
            force_partial=force_partial,
        ),
    }


def lineage_observation_coverage(
    observed: int,
    *,
    complete: bool,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe runtime lineage coverage without inventing an expected count."""
    observed = max(int(observed), 0)
    return {
        "expected": None,
        "observed": observed,
        "status": (
            "complete" if observed > 0 and complete else "partial" if observed > 0 else "unavailable"
        ),
        "basis": "observed_runtime_identity_and_capture_integrity",
        **dict(context or {}),
    }


def coverage_status(
    expected: int,
    observed: int,
    *,
    prerequisite: bool,
    force_partial: bool = False,
) -> str:
    if not prerequisite or expected <= 0:
        return "unavailable"
    if observed >= expected and not force_partial:
        return "complete"
    return "partial" if observed > 0 else "unavailable"


def combine_availability(*values: str) -> str:
    if all(value == "complete" for value in values):
        return "complete"
    if any(value in {"complete", "partial"} for value in values):
        return "partial"
    return "unavailable"


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def integer_value(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def finite_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
