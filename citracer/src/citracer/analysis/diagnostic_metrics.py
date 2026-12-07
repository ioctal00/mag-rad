from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any

from citracer.core.model import digest
from citracer.core.plan_rows import effective_rows, finite_number
from citracer.core.sql import sql_hash

DIAGNOSTIC_METRICS_SCHEMA_VERSION = "citracer-diagnostic-metrics-v1"


def build_diagnostic_metrics(
    operator_graph: Mapping[str, Any],
    temporal_view: Mapping[str, Any],
    capture_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive attention signals without assigning a root cause or pressure score."""
    nodes = {
        str(node["id"]): node
        for node in operator_graph.get("nodes", [])
        if isinstance(node, Mapping) and node.get("id") is not None
    }
    edges = [edge for edge in operator_graph.get("edges", []) if isinstance(edge, Mapping)]
    plan_children = plan_children_by_parent(edges)
    statement_root_ids = analysis_statement_roots(nodes, edges)
    operator_ids = {
        str(node["id"])
        for root_id in statement_root_ids
        for node in descendants_of(root_id, plan_children, nodes)
    }
    block_size = postgres_block_size_bytes(capture_context or {})

    cardinality = cardinality_estimation(nodes, operator_ids)
    row_flow = row_flow_boundaries(nodes, edges, operator_ids)
    execution_records = worker_execution_measurements(nodes, edges, plan_children, block_size)
    data_volume = data_volume_measurements(nodes, operator_ids, execution_records, block_size)
    task_groups = task_distribution_groups(execution_records, temporal_view)
    task_scopes = task_distribution_scopes(execution_records)
    scope_rollups = scoped_distribution_rollups(execution_records)
    spill = spill_intensity(
        nodes,
        statement_root_ids,
        plan_children,
        temporal_view,
        block_size,
    )
    critical_path = temporal_view.get("critical_path")
    if not isinstance(critical_path, Mapping):
        critical_path = {
            "status": "unavailable",
            "reason": "temporal_critical_path_missing",
            "path_interval_ids": [],
            "path_execution_node_ids": [],
            "path_task_node_ids": [],
        }

    return {
        "schema_version": DIAGNOSTIC_METRICS_SCHEMA_VERSION,
        "scope": "single_execution_attention_signals",
        "cardinality_estimation": cardinality,
        "row_flow": row_flow,
        "data_volume": data_volume,
        "task_distribution": {
            "execution_count": len(execution_records),
            "task_count": sum(
                record["record_kind"] == "citus_task" for record in execution_records
            ),
            "repartition_statement_count": sum(
                record["record_kind"] == "repartition_stage_statement"
                for record in execution_records
            ),
            "executions": execution_records,
            "groups": task_groups,
            "scopes": task_scopes,
            "scope_rollups": scope_rollups,
            "dimensions": [
                "input_rows",
                "output_rows",
                "duration_ms",
                "temp_bytes",
                "transferred_bytes",
            ],
        },
        "spill_intensity": spill,
        "critical_path": dict(critical_path),
        "interpretation": {
            "root_cause": "not_assigned",
            "cross_metric_score": "not_defined",
            "critical_path_method": critical_path.get("method"),
            "note": (
                "These values identify unusual estimates, row-flow changes, task "
                "dispersion, weak overlap, spill evidence, and the latest-completing "
                "runtime chain. They do not establish causality."
            ),
        },
    }


def data_volume_measurements(
    nodes: Mapping[str, Mapping[str, Any]],
    operator_ids: set[str],
    execution_records: list[dict[str, Any]],
    block_size_bytes: int | None,
) -> dict[str, Any]:
    """Keep operator, buffer-page, and network byte semantics separate."""
    scans: list[dict[str, Any]] = []
    for node_id in sorted(operator_ids):
        node = nodes.get(node_id)
        if node is None or not is_base_relation_scan(node):
            continue
        props = properties(node)
        rows = effective_rows(props)
        hit = non_negative_number(props.get("Shared Hit Blocks"))
        read = non_negative_number(props.get("Shared Read Blocks"))
        buffer_observed = hit is not None or read is not None
        hit_blocks = hit or 0.0
        read_blocks = read or 0.0
        touched_blocks = hit_blocks + read_blocks if buffer_observed else None
        scans.append(
            {
                "operator_node_id": node_id,
                "operator_type": str(props.get("Node Type") or "Unknown"),
                "relation_name": props.get("Relation Name"),
                "scan_tuple_emissions": rows,
                "operator_output_bytes": {
                    "availability": "unsupported",
                    "reason_code": "postgres_executor_has_no_operator_edge_byte_counter",
                    "measurement_kind": "observed",
                    "unit": "bytes",
                },
                "shared_hit_blocks": hit if hit is not None else None,
                "shared_read_blocks": read if read is not None else None,
                "shared_touched_blocks": touched_blocks,
                "shared_hit_bytes": (
                    hit_blocks * block_size_bytes
                    if buffer_observed and block_size_bytes is not None
                    else None
                ),
                "shared_read_bytes": (
                    read_blocks * block_size_bytes
                    if buffer_observed and block_size_bytes is not None
                    else None
                ),
                "shared_touched_bytes": (
                    touched_blocks * block_size_bytes
                    if touched_blocks is not None and block_size_bytes is not None
                    else None
                ),
                "buffer_measurement_kind": "observed" if buffer_observed else "unavailable",
                "buffer_byte_measurement_kind": (
                    "derived" if buffer_observed and block_size_bytes is not None else "unavailable"
                ),
                "evidence_refs": [node_id],
            }
        )

    network_payloads = [
        {
            "boundary": "worker_to_regional_coordinator",
            "task_node_id": record.get("task_node_id"),
            "worker_execution_node_id": record.get("worker_execution_node_id"),
            "worker_host": record.get("worker_host"),
            "payload_bytes": record.get("transferred_bytes"),
            "measurement_kind": (
                "observed" if record.get("transferred_bytes") is not None else "unavailable"
            ),
            "evidence_refs": record.get("evidence_refs", []),
        }
        for record in execution_records
        if record.get("record_kind") == "citus_task"
    ]

    return {
        "block_size_bytes": block_size_bytes,
        "block_size_availability": "observed" if block_size_bytes else "missing",
        "scan_operator_count": len(scans),
        "scan_operators": scans,
        "worker_to_region_payloads": network_payloads,
        "semantics": {
            "scan_tuple_emissions": (
                "Loop-aware tuples emitted by a scan operator; not unique rows or physical bytes."
            ),
            "operator_output_bytes": (
                "Unavailable without executor-node instrumentation. PostgreSQL Plan Width "
                "is not substituted for an observed runtime byte counter."
            ),
            "shared_touched_bytes": (
                "Shared hit plus read blocks multiplied by captured PostgreSQL block_size; "
                "page-access volume, not tuple or network payload."
            ),
            "worker_to_region_payloads": (
                "Direct Citus tuple_data_received payload on the worker-to-regional boundary."
            ),
        },
    }


def cardinality_estimation(
    nodes: Mapping[str, Mapping[str, Any]],
    operator_ids: set[str],
) -> dict[str, Any]:
    observations: list[dict[str, Any]] = []
    eligible = 0
    for node_id, node in nodes.items():
        if node_id not in operator_ids or not is_plan_operator(node):
            continue
        props = properties(node)
        actual = finite_number(props.get("Actual Rows"))
        planned = finite_number(props.get("Plan Rows"))
        if actual is None or planned is None:
            continue
        eligible += 1
        signed = math.log2((actual + 1.0) / (planned + 1.0))
        observations.append(
            {
                "operator_node_id": node_id,
                "operator_type": str(props.get("Node Type") or "Unknown"),
                "actual_rows_per_loop": actual,
                "planned_rows_per_loop": planned,
                "actual_loops": finite_number(props.get("Actual Loops")),
                "signed_log2_error": signed,
                "absolute_log2_error": abs(signed),
                "direction": (
                    "underestimated" if signed > 0 else "overestimated" if signed < 0 else "exact"
                ),
                "evidence_refs": [node_id],
            }
        )
    observations.sort(key=lambda item: (-item["absolute_log2_error"], item["operator_node_id"]))
    return {
        "formula": "log2((actual_rows_per_loop + 1) / (planned_rows_per_loop + 1))",
        "availability": "observed" if observations else "missing",
        "operator_count": len(observations),
        "max_absolute_log2_error": (
            observations[0]["absolute_log2_error"] if observations else None
        ),
        "largest_error_operator_node_id": (
            observations[0]["operator_node_id"] if observations else None
        ),
        "underestimated_operator_count": sum(
            item["signed_log2_error"] > 0 for item in observations
        ),
        "overestimated_operator_count": sum(item["signed_log2_error"] < 0 for item in observations),
        "observations": observations,
        "interpretation": (
            "The comparison uses PostgreSQL per-loop Actual Rows and Plan Rows. "
            "Positive values mean underestimation; negative values mean overestimation."
        ),
    }


def row_flow_boundaries(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    operator_ids: set[str],
) -> dict[str, Any]:
    child_counts: dict[str, int] = defaultdict(int)
    for edge in edges:
        if edge.get("relation") == "plan_child":
            child_counts[str(edge.get("source"))] += 1

    observations: list[dict[str, Any]] = []
    for edge in edges:
        if edge.get("relation") != "plan_child":
            continue
        parent_id = str(edge.get("source"))
        child_id = str(edge.get("target"))
        if parent_id not in operator_ids or child_id not in operator_ids:
            continue
        parent = nodes.get(parent_id)
        child = nodes.get(child_id)
        if parent is None or child is None:
            continue
        output_rows = effective_rows(properties(parent))
        input_rows = effective_rows(properties(child))
        if output_rows is None or input_rows is None:
            continue
        ratio = (output_rows + 1.0) / (input_rows + 1.0)
        observations.append(
            {
                "edge_id": str(edge.get("id") or ""),
                "parent_operator_node_id": parent_id,
                "child_operator_node_id": child_id,
                "parent_operator_type": str(properties(parent).get("Node Type") or "Unknown"),
                "child_operator_type": str(properties(child).get("Node Type") or "Unknown"),
                "child_index": integer(edge.get("attributes", {}).get("child_index")),
                "input_role": input_role(edge),
                "input_effective_rows": input_rows,
                "output_effective_rows": output_rows,
                "row_flow_ratio": ratio,
                "log2_row_flow": math.log2(ratio),
                "classification": row_flow_classification(input_rows, output_rows, ratio),
                "parent_input_count": child_counts[parent_id],
                "evidence_refs": [str(edge.get("id") or ""), parent_id, child_id],
            }
        )
    observations.sort(key=lambda item: (-abs(item["log2_row_flow"]), item["edge_id"]))
    return {
        "formula": "(parent_output_effective_rows + 1) / (child_output_effective_rows + 1)",
        "availability": "observed" if observations else "missing",
        "boundary_count": len(observations),
        "strong_reduction_count": sum(
            item["classification"] == "strong_reduction" for item in observations
        ),
        "amplification_count": sum(
            item["classification"] in {"amplification", "strong_amplification"}
            for item in observations
        ),
        "observations": observations,
        "classification_contract": {
            "strong_reduction": "RF <= 0.25",
            "reduction": "0.25 < RF < 1",
            "passthrough": "RF = 1",
            "amplification": "1 < RF < 4",
            "strong_amplification": "RF >= 4",
        },
        "interpretation": (
            "Each value describes one local PostgreSQL parent-child plan boundary. "
            "For joins it is branch-relative and is not a claim that amplification is erroneous."
        ),
    }


def worker_execution_measurements(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    plan_children: Mapping[str, list[str]],
    block_size_bytes: int | None,
) -> list[dict[str, Any]]:
    group_by_task: dict[str, str] = {}
    execution_bindings: dict[str, dict[str, str | None]] = {}
    roots_by_execution: dict[str, list[str]] = defaultdict(list)
    stage_parent_by_root: dict[str, str] = {}
    for edge in edges:
        if edge.get("relation") == "citus_task":
            group_by_task[str(edge.get("target") or "")] = str(edge.get("source") or "")

    for edge in edges:
        relation = str(edge.get("relation") or "")
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if relation == "actual_worker_execution":
            execution_bindings[target] = {
                "record_kind": "citus_task",
                "task_node_id": source,
                "group_node_id": group_by_task.get(source),
            }
        elif relation == "group_scoped_worker_execution":
            execution_bindings[target] = {
                "record_kind": "equivalent_execution_group_task",
                "task_node_id": None,
                "group_node_id": source,
            }
        elif relation == "repartition_stage_worker_execution":
            execution_bindings[target] = {
                "record_kind": "repartition_stage_statement",
                "task_node_id": None,
                "group_node_id": source,
            }
        elif relation == "actual_worker_plan":
            roots_by_execution[source].append(target)
        elif relation in {"regional_plan", "citus_internal_stage_plan"}:
            stage_parent_by_root[target] = source

    records: list[dict[str, Any]] = []
    for execution_id, binding in sorted(execution_bindings.items()):
        task_id = binding["task_node_id"]
        task = nodes.get(str(task_id), {}) if task_id is not None else {}
        execution = nodes.get(execution_id, {})
        group_node_id = binding["group_node_id"]
        group_node = nodes.get(str(group_node_id), {}) if group_node_id else {}
        group_attrs = group_node.get("attributes", {})
        if not isinstance(group_attrs, Mapping):
            group_attrs = {}
        canonical_stage_id = group_attrs.get("canonical_stage_id")
        parent_node = nodes.get(stage_parent_by_root.get(str(group_node_id), ""), {})
        parent_attrs = parent_node.get("attributes", {})
        if not isinstance(parent_attrs, Mapping):
            parent_attrs = {}
        stage_instance_id = str(canonical_stage_id or group_node_id or "") or None
        stage_id = stage_semantic_id(group_attrs, parent_attrs)
        stage_instance_identity_kind = (
            "canonical" if canonical_stage_id else "graph_binding" if group_node_id else None
        )
        roots = roots_by_execution.get(execution_id, [])
        if not roots:
            continue
        for root_id in roots:
            root = nodes.get(root_id)
            if root is None:
                continue
            descendants = descendants_of(root_id, plan_children, nodes)
            scans = [node for node in descendants if is_base_relation_scan(node)]
            task_attrs = task.get("attributes", {})
            exec_attrs = execution.get("attributes", {})
            task_shard_id = str(task_attrs.get("shard_id") or "") or None
            scan_measurements = []
            for scan in scans:
                physical_relation = physical_relation_name(scan)
                if physical_relation is None:
                    continue
                inferred_shard_id = relation_shard_id(physical_relation)
                matching_task_shard_id = (
                    task_shard_id
                    if inferred_shard_id is not None
                    and task_shard_id == inferred_shard_id
                    else None
                )
                scan_measurements.append(
                    {
                        "entity_id": str(scan.get("id") or ""),
                        "operator_node_id": str(scan.get("id") or ""),
                        "relation": logical_relation_name(physical_relation),
                        "physical_relation": physical_relation,
                        "shard_id": inferred_shard_id,
                        "task_shard_id": matching_task_shard_id,
                        "shard_identity_kind": (
                            "task_and_physical_relation"
                            if matching_task_shard_id
                            else "physical_relation"
                            if inferred_shard_id
                            else None
                        ),
                        "input_rows": effective_rows(properties(scan)),
                        "evidence_refs": [
                            ref
                            for ref in (execution_id, root_id, scan.get("id"))
                            if ref
                        ],
                    }
                )
            physical_relations = sorted(
                {
                    relation
                    for node in scans
                    if (relation := physical_relation_name(node)) is not None
                }
            )
            relation_families = sorted(
                {logical_relation_name(relation) for relation in physical_relations}
            )
            inferred_shard_ids = sorted(
                {
                    shard_id
                    for relation in physical_relations
                    if (shard_id := relation_shard_id(relation)) is not None
                }
            )
            input_values = [
                value for node in scans if (value := effective_rows(properties(node))) is not None
            ]
            input_rows = sum(input_values) if input_values else None
            output_rows = effective_rows(properties(root))
            temp_blocks = finite_number(properties(root).get("Temp Written Blocks"))
            transferred = parse_byte_size(task_attrs.get("tuple_data_received"))
            duration = finite_number(exec_attrs.get("duration_ms"))
            records.append(
                {
                    "record_kind": binding["record_kind"],
                    "task_node_id": task_id,
                    "worker_execution_node_id": execution_id,
                    "worker_plan_root_node_id": root_id,
                    "group_node_id": group_node_id,
                    "stage_id": stage_id,
                    "stage_instance_id": stage_instance_id,
                    "stage_role": group_attrs.get("citus_stage_role"),
                    "stage_identity_kind": "semantic_signature" if stage_id else None,
                    "stage_instance_identity_kind": stage_instance_identity_kind,
                    "region": exec_attrs.get("region") or task_attrs.get("region"),
                    "worker_host": exec_attrs.get("worker_host")
                    or task_attrs.get("worker_endpoint"),
                    "query_id": exec_attrs.get("query_id"),
                    "task_id": task_attrs.get("task_id"),
                    "shard_id": task_attrs.get("shard_id"),
                    "inferred_shard_ids": inferred_shard_ids,
                    "physical_relations": physical_relations,
                    "relation_families": relation_families,
                    "scan_measurements": scan_measurements,
                    "input_rows": input_rows,
                    "output_rows": output_rows,
                    "duration_ms": duration,
                    "temp_written_blocks": temp_blocks,
                    "temp_bytes": (
                        temp_blocks * block_size_bytes
                        if temp_blocks is not None and block_size_bytes is not None
                        else None
                    ),
                    "transferred_bytes": transferred,
                    "evidence_refs": [
                        ref for ref in (task_id, execution_id, root_id) if ref is not None
                    ],
                }
            )
    return records


def task_distribution_groups(
    task_records: list[dict[str, Any]],
    temporal_view: Mapping[str, Any],
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in task_records:
        key = str(record.get("group_node_id") or f"region:{record.get('region') or 'unknown'}")
        groups[key].append(record)

    intervals = [
        item
        for item in temporal_view.get("wall_clock_intervals", [])
        if isinstance(item, Mapping)
        and item.get("kind") in {"citus_task_execution", "citus_repartition_stage_execution"}
    ]
    intervals_by_record: dict[str, Mapping[str, Any]] = {}
    for item in intervals:
        task_id = item.get("task_node_id")
        execution_id = item.get("worker_execution_node_id") or item.get("execution_node_id")
        if task_id is not None:
            intervals_by_record[f"task:{task_id}"] = item
        if execution_id is not None:
            intervals_by_record[f"execution:{execution_id}"] = item

    result = []
    for group_id, records in sorted(groups.items()):
        dimensions = record_distributions(records)
        group_intervals = []
        for record in records:
            task_key = (
                f"task:{record['task_node_id']}" if record.get("task_node_id") is not None else None
            )
            execution_key = f"execution:{record['worker_execution_node_id']}"
            interval = (
                intervals_by_record.get(task_key) if task_key is not None else None
            ) or intervals_by_record.get(execution_key)
            if interval is not None:
                group_intervals.append(interval)
        overlap = parallelism_summary(group_intervals, len(records))
        duration_values = [
            float(record["duration_ms"])
            for record in records
            if finite_number(record.get("duration_ms")) is not None
        ]
        result.append(
            {
                "group_node_id": group_id,
                "execution_count": len(records),
                "task_count": sum(record["record_kind"] == "citus_task" for record in records),
                "repartition_statement_count": sum(
                    record["record_kind"] == "repartition_stage_statement" for record in records
                ),
                "measured_execution_interval_count": len(group_intervals),
                "dimensions": dimensions,
                "straggler": straggler_summary(duration_values, overlap),
                "parallelism": overlap,
                "evidence_refs": sorted(
                    {ref for record in records for ref in record["evidence_refs"]}
                ),
            }
        )
    return result


def stage_semantic_id(
    stage_attributes: Mapping[str, Any],
    parent_attributes: Mapping[str, Any],
) -> str | None:
    stage_role = stage_attributes.get("citus_stage_role")
    stage_properties = stage_attributes.get("properties")
    if not isinstance(stage_properties, Mapping):
        stage_properties = {}
    source_sql = parent_attributes.get("source_remote_sql")
    signature = {
        "stage_role": stage_role,
        "source_sql_hash": sql_hash(source_sql),
        "plan_path": stage_attributes.get("plan_path") or [],
        "parent_custom_scan_path": stage_attributes.get("parent_custom_scan_path") or [],
        "node_type": stage_properties.get("Node Type"),
        "custom_plan_provider": stage_properties.get("Custom Plan Provider"),
        "output": stage_properties.get("Output"),
    }
    if not any(
        value
        for name, value in signature.items()
        if name not in {"plan_path", "parent_custom_scan_path"}
    ):
        return None
    return f"stage-signature:{digest(signature)}"


def task_distribution_scopes(
    task_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Describe shard/task dispersion without discarding physical placement."""
    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    scope_metadata: dict[tuple[str, ...], dict[str, Any]] = {}

    def add(
        key: tuple[str, ...],
        scope: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        grouped[key].append(record)
        scope_metadata[key] = scope

    for record in task_records:
        region = str(record.get("region") or "unknown")
        worker = str(record.get("worker_host") or "unknown")
        query_id = str(record.get("query_id") or "")
        stage_id = str(record.get("stage_id") or "")
        add(("global",), {"type": "global"}, record)
        add(("region", region), {"type": "region", "region": region}, record)
        add(
            ("worker", region, worker),
            {"type": "worker", "region": region, "worker_host": worker},
            record,
        )
        if query_id:
            add(
                ("worker_query", region, worker, query_id),
                {
                    "type": "worker_query",
                    "region": region,
                    "worker_host": worker,
                    "query_id": query_id,
                },
                record,
            )
        if stage_id:
            stage_scope = {
                "type": "stage",
                "region": region,
                "stage_id": stage_id,
                "stage_role": record.get("stage_role"),
                "stage_identity_kind": record.get("stage_identity_kind"),
            }
            add(("stage", region, stage_id), stage_scope, record)
            add(
                ("worker_stage", region, worker, stage_id),
                {
                    **stage_scope,
                    "type": "worker_stage",
                    "worker_host": worker,
                },
                record,
            )

        for scan_record in scan_distribution_records([record]):
            relation = str(scan_record["relation"])
            add(
                ("relation", region, relation),
                {"type": "relation", "region": region, "relation": relation},
                scan_record,
            )
            add(
                ("worker_relation", region, worker, relation),
                {
                    "type": "worker_relation",
                    "region": region,
                    "worker_host": worker,
                    "relation": relation,
                },
                scan_record,
            )
            if query_id:
                add(
                    ("worker_query_relation", region, worker, query_id, relation),
                    {
                        "type": "worker_query_relation",
                        "region": region,
                        "worker_host": worker,
                        "query_id": query_id,
                        "relation": relation,
                    },
                    scan_record,
                )

            shard = resolved_scan_shard(scan_record)
            if shard is None:
                continue
            physical_relation = str(shard["physical_relation"])
            shard_scope = {
                "type": "shard",
                "region": region,
                **shard,
            }
            add(("shard", region, physical_relation), shard_scope, scan_record)
            add(
                ("worker_shard", region, worker, physical_relation),
                {
                    **shard_scope,
                    "type": "worker_shard",
                    "worker_host": worker,
                },
                scan_record,
            )

    result = []
    for key, records in sorted(grouped.items()):
        scope = scope_metadata[key]
        result.append(
            {
                "scope_id": ":".join(key),
                "scope": scope,
                "entity_kind": (
                    "base_relation_scan"
                    if scope.get("type")
                    in {
                        "relation",
                        "worker_relation",
                        "worker_query_relation",
                        "shard",
                        "worker_shard",
                    }
                    else "worker_execution"
                ),
                "execution_count": len(records),
                "dimensions": record_distributions(records),
                "stage_instance_ids": sorted(
                    {
                        str(record["stage_instance_id"])
                        for record in records
                        if record.get("stage_instance_id")
                    }
                ),
                "evidence_refs": sorted(
                    {
                        ref
                        for record in records
                        for ref in record.get("evidence_refs", [])
                    }
                ),
            }
        )
    return result


def scoped_distribution_rollups(
    task_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare accumulated observed work across canonical accounting scopes."""
    relation_records = scan_distribution_records(task_records)
    shard_records = [record for record in relation_records if resolved_scan_shard(record)]
    stage_records = [record for record in task_records if record.get("stage_id")]
    region_records = aggregate_records(
        task_records,
        lambda record: (str(record.get("region") or "unknown"),),
        lambda key: f"region:{key[0]}",
        lambda key, _: {"region": key[0]},
    )
    worker_records = aggregate_records(
        task_records,
        lambda record: (
            str(record.get("region") or "unknown"),
            str(record.get("worker_host") or "unknown"),
        ),
        lambda key: f"worker:{key[0]}:{key[1]}",
        lambda key, _: {"region": key[0], "worker_host": key[1]},
    )
    stage_rollups = aggregate_records(
        stage_records,
        lambda record: (
            str(record.get("region") or "unknown"),
            str(record.get("stage_id")),
        ),
        lambda key: f"stage:{key[0]}:{key[1]}",
        lambda key, members: {
            "region": key[0],
            "stage_id": key[1],
            "stage_role": members[0].get("stage_role"),
            "stage_identity_kind": members[0].get("stage_identity_kind"),
            "stage_instance_ids": sorted(
                {
                    str(member["stage_instance_id"])
                    for member in members
                    if member.get("stage_instance_id")
                }
            ),
            "stage_instance_identity_kinds": sorted(
                {
                    str(member["stage_instance_identity_kind"])
                    for member in members
                    if member.get("stage_instance_identity_kind")
                }
            ),
        },
    )
    relation_rollups = aggregate_records(
        relation_records,
        lambda record: (
            str(record.get("region") or "unknown"),
            str(record["relation"]),
        ),
        lambda key: f"relation:{key[0]}:{key[1]}",
        lambda key, _: {"region": key[0], "relation": key[1]},
    )
    shard_rollups = aggregate_records(
        shard_records,
        lambda record: (
            str(record.get("region") or "unknown"),
            str(record["physical_relation"]),
        ),
        lambda key: f"shard:{key[0]}:{key[1]}",
        lambda key, members: {
            "region": key[0],
            **(resolved_scan_shard(members[0]) or {}),
            "worker_hosts": sorted(
                {
                    str(member.get("worker_host") or "unknown")
                    for member in members
                }
            ),
        },
    )
    return {
        "regions": distribution_rollup("region", region_records),
        "workers": distribution_rollup("worker", worker_records),
        "stages": distribution_rollup("stage", stage_rollups),
        "relations": distribution_rollup("relation", relation_rollups),
        "shards": distribution_rollup("shard", shard_rollups),
        "semantics": (
            "Each entity value is the sum of observed execution measurements at "
            "that region, worker, or stage. Duration is summed execution elapsed and "
            "includes waits inside each statement interval; it is neither CPU work nor "
            "occupied wall time. Relation and shard rollups sum scan-level input rows; "
            "join output, duration, temporary bytes, and transferred bytes remain at "
            "execution scopes because they cannot be assigned to one input relation."
        ),
    }


def scan_distribution_records(
    task_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project execution records into attributable base-relation scan inputs."""
    result = []
    for record in task_records:
        for measurement in record.get("scan_measurements") or []:
            if not isinstance(measurement, Mapping) or not measurement.get("relation"):
                continue
            result.append(
                {
                    **dict(measurement),
                    "region": record.get("region"),
                    "worker_host": record.get("worker_host"),
                    "query_id": record.get("query_id"),
                    "stage_id": record.get("stage_id"),
                    "stage_instance_id": record.get("stage_instance_id"),
                    "stage_role": record.get("stage_role"),
                    "stage_identity_kind": record.get("stage_identity_kind"),
                }
            )
    return result


def resolved_scan_shard(record: Mapping[str, Any]) -> dict[str, Any] | None:
    physical_relation = str(record.get("physical_relation") or "") or None
    shard_id = str(record.get("shard_id") or "") or None
    if physical_relation is None or shard_id is None:
        return None
    return {
        "relation": str(record.get("relation") or logical_relation_name(physical_relation)),
        "physical_relation": physical_relation,
        "shard_id": shard_id,
        "task_shard_id": record.get("task_shard_id"),
        "shard_identity_kind": record.get("shard_identity_kind")
        or "physical_relation",
    }


def distribution_rollup(
    entity_kind: str, records: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "entity_kind": entity_kind,
        "entity_count": len(records),
        "dimensions": record_distributions(records),
        "entities": records,
    }


def aggregate_records(
    records: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], tuple[str, ...]],
    entity_id_fn: Callable[[tuple[str, ...]], str],
    metadata_fn: Callable[
        [tuple[str, ...], list[dict[str, Any]]], dict[str, Any]
    ],
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[key_fn(record)].append(record)

    result = []
    for key, members in sorted(grouped.items()):
        item: dict[str, Any] = {
            "entity_id": entity_id_fn(key),
            "execution_count": len(members),
            "evidence_refs": sorted(
                {
                    ref
                    for member in members
                    for ref in member.get("evidence_refs", [])
                }
            ),
            **metadata_fn(key, members),
        }
        for dimension in DISTRIBUTION_DIMENSIONS:
            values = [
                float(member[dimension])
                for member in members
                if finite_number(member.get(dimension)) is not None
            ]
            item[dimension] = sum(values) if values else None
        result.append(item)
    return result


DISTRIBUTION_DIMENSIONS = (
    "input_rows",
    "output_rows",
    "duration_ms",
    "temp_bytes",
    "transferred_bytes",
)


def record_distributions(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        dimension: distribution(
            [record.get(dimension) for record in records],
            dimension,
            entity_ids=[record_entity_id(record) for record in records],
        )
        for dimension in DISTRIBUTION_DIMENSIONS
    }


def record_entity_id(record: Mapping[str, Any]) -> str:
    return str(
        record.get("entity_id")
        or record.get("task_node_id")
        or record.get("worker_execution_node_id")
        or record.get("operator_node_id")
        or "unknown"
    )


def spill_intensity(
    nodes: Mapping[str, Mapping[str, Any]],
    root_ids: list[str],
    plan_children: Mapping[str, list[str]],
    temporal_view: Mapping[str, Any],
    block_size_bytes: int | None,
) -> dict[str, Any]:
    statements = []
    for root_id in root_ids:
        root = nodes.get(root_id)
        if root is None:
            continue
        temp_blocks = finite_number(properties(root).get("Temp Written Blocks"))
        descendants = descendants_of(root_id, plan_children, nodes)
        scans = [node for node in descendants if is_base_relation_scan(node)]
        processed_values = [
            value for node in scans if (value := effective_rows(properties(node))) is not None
        ]
        processed_rows = sum(processed_values) if processed_values else None
        temp_bytes = (
            temp_blocks * block_size_bytes
            if temp_blocks is not None and block_size_bytes is not None
            else None
        )
        statement_time = finite_number(properties(root).get("Actual Total Time"))
        statements.append(
            {
                "statement_root_node_id": root_id,
                "temp_written_blocks": temp_blocks,
                "temp_bytes": temp_bytes,
                "processed_scan_tuple_emissions": processed_rows,
                "temp_bytes_per_processed_row": (
                    temp_bytes / (processed_rows + 1.0)
                    if temp_bytes is not None and processed_rows is not None
                    else None
                ),
                "statement_inclusive_time_ms": statement_time,
                "spill_observed": bool(temp_blocks is not None and temp_blocks > 0),
                "evidence_refs": [root_id],
            }
        )

    gac = next(
        (
            item
            for item in temporal_view.get("wall_clock_intervals", [])
            if isinstance(item, Mapping) and item.get("kind") == "gac_query"
        ),
        None,
    )
    query_runtime = (
        (float(gac["finished_at_unix"]) - float(gac["started_at_unix"])) * 1000.0
        if gac is not None
        else None
    )
    spilling_times = [
        float(item["statement_inclusive_time_ms"])
        for item in statements
        if item["spill_observed"] and item["statement_inclusive_time_ms"] is not None
    ]
    return {
        "block_size_bytes": block_size_bytes,
        "block_size_availability": "observed" if block_size_bytes else "missing",
        "statement_count": len(statements),
        "spilling_statement_count": sum(item["spill_observed"] for item in statements),
        "statements": statements,
        "max_temp_bytes_per_processed_row": max(
            (
                float(item["temp_bytes_per_processed_row"])
                for item in statements
                if item["temp_bytes_per_processed_row"] is not None
            ),
            default=None,
        ),
        "spill_related_time_over_query_runtime": {
            "value": None,
            "availability": "unsupported",
            "reason_code": "explain_does_not_isolate_spill_elapsed_time",
        },
        "max_spilling_statement_inclusive_time_over_query_runtime_proxy": {
            "value": (
                max(spilling_times) / query_runtime
                if spilling_times and query_runtime and query_runtime > 0
                else None
            ),
            "availability": (
                "observed" if spilling_times and query_runtime and query_runtime > 0 else "missing"
            ),
            "measurement_kind": "proxy",
            "interpretation": (
                "Maximum inclusive time of a statement carrying spill evidence divided "
                "by query wall time. This is not isolated spill cost."
            ),
        },
    }


def parallelism_summary(
    intervals: list[Mapping[str, Any]], expected_task_count: int
) -> dict[str, Any]:
    if not intervals:
        return {
            "availability": "missing",
            "reason_code": "task_intervals_missing",
            "interval_count": 0,
            "expected_task_count": expected_task_count,
            "parallelism_gap": None,
        }
    starts = [float(item["started_at_unix"]) for item in intervals]
    finishes = [float(item["finished_at_unix"]) for item in intervals]
    durations = [
        max(finish - start, 0.0) * 1000.0 for start, finish in zip(starts, finishes, strict=True)
    ]
    span_ms = (max(finishes) - min(starts)) * 1000.0
    count = len(durations)
    gap = 1.0 - sum(durations) / (count * span_ms) if count > 0 and span_ms > 0 else None
    return {
        "availability": "observed" if count == expected_task_count else "partial",
        "interval_count": count,
        "expected_task_count": expected_task_count,
        "work_ms": sum(durations),
        "job_interval_ms": span_ms,
        "parallelism_gap": min(max(gap, 0.0), 1.0) if gap is not None else None,
        "formula": "1 - sum(task_duration) / (N * (latest_finish - earliest_start))",
        "interpretation": (
            "Zero means complete temporal overlap. Larger values indicate gaps or "
            "serialization; the value is not CPU efficiency."
        ),
    }


def straggler_summary(durations_ms: list[float], parallelism: Mapping[str, Any]) -> dict[str, Any]:
    if not durations_ms:
        return {
            "availability": "missing",
            "straggler_ratio": None,
            "slowest_task_share_of_job_interval": None,
        }
    median = statistics.median(durations_ms)
    slowest = max(durations_ms)
    job_interval = finite_number(parallelism.get("job_interval_ms"))
    return {
        "availability": "observed",
        "slowest_task_duration_ms": slowest,
        "median_task_duration_ms": median,
        "straggler_ratio": slowest / median if median > 0 else None,
        "slowest_task_share_of_job_interval": (
            slowest / job_interval if job_interval is not None and job_interval > 0 else None
        ),
        "formula": "max(task_duration) / median(task_duration)",
    }


def distribution(
    values: list[Any],
    dimension: str,
    *,
    entity_ids: list[str] | None = None,
) -> dict[str, Any]:
    observed = [
        (float(value), entity_ids[index] if entity_ids else None)
        for index, value in enumerate(values)
        if finite_number(value) is not None and float(value) >= 0
    ]
    clean = [value for value, _ in observed]
    if not clean:
        return {
            "dimension": dimension,
            "availability": "missing",
            "count": 0,
            "isf": None,
            "cv": None,
            "gini": None,
        }
    ordered = sorted(clean)
    mean = statistics.fmean(clean)
    p50 = quantile(ordered, 0.50)
    p95 = quantile(ordered, 0.95)
    maximum, hottest_entity_id = max(observed, key=lambda item: item[0])
    return {
        "dimension": dimension,
        "availability": "observed" if len(clean) == len(values) else "partial",
        "count": len(clean),
        "sample_size": len(clean),
        "quantile_convention": "linear_interpolation_h=(n-1)*q",
        "sum": sum(clean),
        "minimum": ordered[0],
        "p50": p50,
        "p95": p95,
        "maximum": maximum,
        "mean": mean,
        "median": p50,
        "max_to_p50": maximum / p50 if p50 > 0 else None,
        "max_to_p50_status": (
            "observed" if p50 > 0 else "undefined_zero_baseline"
        ),
        "hottest_entity_id": hottest_entity_id,
        "isf": maximum / mean if mean > 0 else 0.0,
        "cv": statistics.pstdev(clean) / mean if mean > 0 else 0.0,
        "gini": gini(clean),
        "formulas": {
            "isf": "max(x) / mean(x)",
            "cv": "population_stddev(x) / mean(x)",
            "gini": "sum_i((2*i-n-1)*x_i) / (n*sum(x)), sorted x",
        },
    }


def quantile(ordered: list[float], probability: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def logical_relation_name(relation: str) -> str:
    return re.sub(r"_\d+$", "", relation.strip('"'))


def physical_relation_name(node: Mapping[str, Any]) -> str | None:
    props = properties(node)
    relation = str(props.get("Relation Name") or "").strip('"')
    if not relation:
        return None
    schema = str(props.get("Schema") or "").strip('"')
    return f"{schema}.{relation}" if schema else relation


def relation_shard_id(relation: str) -> str | None:
    match = re.search(r"_(\d+)$", relation.strip('"'))
    return match.group(1) if match else None


def gini(values: list[float]) -> float:
    ordered = sorted(values)
    total = sum(ordered)
    if not ordered or total == 0:
        return 0.0
    size = len(ordered)
    weighted = sum((2 * index - size - 1) * value for index, value in enumerate(ordered, 1))
    return weighted / (size * total)


def row_flow_classification(input_rows: float, output_rows: float, ratio: float) -> str:
    if input_rows == 0 and output_rows == 0:
        return "empty_boundary"
    if ratio <= 0.25:
        return "strong_reduction"
    if ratio < 1.0:
        return "reduction"
    if ratio >= 4.0:
        return "strong_amplification"
    if ratio > 1.0:
        return "amplification"
    return "passthrough"


def input_role(edge: Mapping[str, Any]) -> str | None:
    index = integer(edge.get("attributes", {}).get("child_index"))
    if index == 0:
        return "outer_or_only_child"
    if index == 1:
        return "inner_child"
    return f"child_{index}" if index is not None else None


def analysis_statement_roots(
    nodes: Mapping[str, Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
) -> list[str]:
    task_bound_executions = {
        str(edge.get("target"))
        for edge in edges
        if edge.get("relation") in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
            "repartition_stage_worker_execution",
        }
    }
    roots = set()
    for edge in edges:
        relation = str(edge.get("relation") or "")
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if target not in nodes:
            continue
        if relation in {"gac_plan", "regional_plan", "citus_internal_stage_plan"}:
            roots.add(target)
        elif relation == "actual_worker_plan" and source in task_bound_executions:
            roots.add(target)
    return sorted(roots)


def plan_children_by_parent(
    edges: list[Mapping[str, Any]],
) -> dict[str, list[str]]:
    children: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for edge in edges:
        if edge.get("relation") != "plan_child":
            continue
        parent = str(edge.get("source"))
        child = str(edge.get("target"))
        index = integer(edge.get("attributes", {}).get("child_index")) or 0
        children[parent].append((index, child))
    return {parent: [child for _, child in sorted(items)] for parent, items in children.items()}


def descendants_of(
    root_id: str,
    children: Mapping[str, list[str]],
    nodes: Mapping[str, Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    result = []
    stack = [root_id]
    visited = set()
    while stack:
        current = stack.pop()
        if current in visited or current not in nodes:
            continue
        visited.add(current)
        result.append(nodes[current])
        stack.extend(reversed(children.get(current, [])))
    return result


_NON_SETTING_BUNDLE_KEYS = frozenset({
    "gac_plan",
    "regional_plans",
    "worker_actual_plans",
    "coordinator_task_plans",
    "executor_timing",
    "citus_intermediate_lifecycle",
    "executor_lifecycle",
    "gac_network_observation",
    "correlation",
    "capture_diagnostics",
    "clock_alignment",
    "query_timing",
    "activity",
    "activities",
    "events",
    "documents",
    "lifecycle_events",
    "nodes",
    "edges",
    "Plan",
    "Plans",
})


def postgres_block_size_bytes(context: Mapping[str, Any]) -> int | None:
    direct = find_positive_integer(
        context, "postgres_block_size_bytes", skip_keys=_NON_SETTING_BUNDLE_KEYS
    )
    if direct and direct > 0:
        return direct
    for setting in iter_effective_settings(context, skip_keys=_NON_SETTING_BUNDLE_KEYS):
        if str(setting.get("name") or "") != "block_size":
            continue
        value = finite_number(setting.get("setting") or setting.get("value"))
        if value is None:
            continue
        unit = str(setting.get("unit") or "").lower()
        multiplier = 1024 if unit == "kb" else 1
        return int(value * multiplier)
    direct = find_positive_integer(context, "postgres_block_size_bytes")
    if direct and direct > 0:
        return direct
    for setting in iter_effective_settings(context):
        if str(setting.get("name") or "") != "block_size":
            continue
        value = finite_number(setting.get("setting") or setting.get("value"))
        if value is None:
            continue
        unit = str(setting.get("unit") or "").lower()
        multiplier = 1024 if unit == "kb" else 1
        return int(value * multiplier)
    return None


_SCALAR_TYPES = {str, int, float, bool, type(None)}


def find_positive_integer(
    value: Any,
    key: str,
    *,
    skip_keys: frozenset[str] | None = None,
) -> int | None:
    stack = [value]
    scalars = _SCALAR_TYPES
    while stack:
        current = stack.pop()
        current_type = type(current)
        if current_type is dict:
            if key in current:
                candidate = integer(current[key])
                if candidate is not None and candidate > 0:
                    return candidate
            if skip_keys is not None:
                items = [
                    child
                    for k, child in current.items()
                    if k not in skip_keys
                ]
            else:
                items = list(current.values())
            for idx in range(len(items) - 1, -1, -1):
                child = items[idx]
                child_type = type(child)
                if child_type is dict or child_type is list:
                    stack.append(child)
                elif child_type not in scalars and isinstance(child, Mapping):
                    stack.append(child)
        elif current_type is list:
            for idx in range(len(current) - 1, -1, -1):
                child = current[idx]
                child_type = type(child)
                if child_type is dict or child_type is list:
                    stack.append(child)
                elif child_type not in scalars and isinstance(child, Mapping):
                    stack.append(child)
        elif isinstance(current, Mapping):
            candidate = integer(current.get(key))
            if candidate is not None and candidate > 0:
                return candidate
            if skip_keys is not None:
                items = [
                    child
                    for k, child in current.items()
                    if k not in skip_keys
                ]
            else:
                items = list(current.values())
            for idx in range(len(items) - 1, -1, -1):
                child = items[idx]
                child_type = type(child)
                if child_type is dict or child_type is list:
                    stack.append(child)
                elif child_type not in scalars and isinstance(child, (Mapping, list)):
                    stack.append(child)
    return None


def iter_effective_settings(
    value: Any,
    *,
    skip_keys: frozenset[str] | None = None,
):
    stack = [value]
    scalars = _SCALAR_TYPES
    while stack:
        current = stack.pop()
        current_type = type(current)
        if current_type is dict or (current_type not in scalars and isinstance(current, Mapping)):
            settings = current.get("effective_settings")
            if settings is not None:
                settings_type = type(settings)
                if settings_type is list:
                    for item in settings:
                        item_type = type(item)
                        if item_type is dict or (item_type not in scalars and isinstance(item, Mapping)):
                            yield item
                elif settings_type is dict or (settings_type not in scalars and isinstance(settings, Mapping)):
                    for name, item in settings.items():
                        item_type = type(item)
                        if item_type is dict or (item_type not in scalars and isinstance(item, Mapping)):
                            yield {"name": name, **item}
                        else:
                            yield {"name": name, "setting": item}
            if skip_keys is not None:
                items = [
                    child
                    for k, child in current.items()
                    if k not in skip_keys and k != "effective_settings"
                ]
            else:
                items = list(current.values())
            for idx in range(len(items) - 1, -1, -1):
                child = items[idx]
                child_type = type(child)
                if child_type is dict or child_type is list:
                    stack.append(child)
                elif child_type not in scalars and isinstance(child, Mapping):
                    stack.append(child)
        elif current_type is list:
            for idx in range(len(current) - 1, -1, -1):
                child = current[idx]
                child_type = type(child)
                if child_type is dict or child_type is list:
                    stack.append(child)
                elif child_type not in scalars and isinstance(child, Mapping):
                    stack.append(child)


def find_effective_settings(value: Any) -> list[Mapping[str, Any]]:
    return list(iter_effective_settings(value))


def properties(node: Mapping[str, Any]) -> Mapping[str, Any]:
    attributes = node.get("attributes")
    if not isinstance(attributes, Mapping):
        return {}
    value = attributes.get("properties")
    return value if isinstance(value, Mapping) else {}


def non_negative_number(value: Any) -> float | None:
    parsed = finite_number(value)
    return parsed if parsed is not None and parsed >= 0 else None


def is_plan_operator(node: Mapping[str, Any]) -> bool:
    return str(node.get("kind") or "").endswith("_operator")


def is_base_relation_scan(node: Mapping[str, Any]) -> bool:
    node_type = str(properties(node).get("Node Type") or "")
    return node_type in {
        "Seq Scan",
        "Index Scan",
        "Index Only Scan",
        "Bitmap Heap Scan",
        "Tid Scan",
        "Tid Range Scan",
        "Sample Scan",
        "Foreign Scan",
    }


def parse_byte_size(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    text = str(value).strip().replace(",", "")
    parts = text.split()
    if not parts:
        return None
    number = finite_number(parts[0])
    if number is None:
        return None
    unit = parts[1].lower() if len(parts) > 1 else "bytes"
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
    multiplier = multipliers.get(unit)
    return number * multiplier if multiplier is not None else None


def integer(value: Any) -> int | None:
    number = finite_number(value)
    return int(number) if number is not None and number.is_integer() else None
