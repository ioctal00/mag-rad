from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SEMANTICS
from citracer.core.model import digest, finalize_canonical_id, json_value
from citracer.core.plan_rows import plan_row_measurement
from citracer.reconstruction.stage_identity import node_stage_id

DISTRIBUTED_STAGE_VIEW_SCHEMA_VERSION = "citracer-distributed-stage-view-v4"

_PHYSICAL_RELATION_RE = re.compile(
    r'(?i)(?:(?:"?([a-z_][\w$]*)"?)\s*\.\s*)?"?([a-z_][\w$]*_\d+)"?'
)
_INTERMEDIATE_RESULT_RE = re.compile(r"\brepartition_(\d+)_(\d+)_(\d+)\b", re.I)


def build_distributed_stage_view(
    operator_graph: Mapping[str, Any],
    intermediate_lifecycle: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe Citus stages without flattening their worker plans into one tree.

    The source graph remains authoritative. This view classifies already-linked
    worker evidence into stage phases so renderers do not need to infer Citus
    semantics independently from raw SQL strings.
    """
    nodes = {
        str(node.get("id")): node
        for node in operator_graph.get("nodes", [])
        if isinstance(node, Mapping) and node.get("id")
    }
    edges = [
        edge
        for edge in operator_graph.get("edges", [])
        if isinstance(edge, Mapping)
    ]
    outgoing = edge_index(edges, "source")
    stages_by_execution = internal_stages_by_execution(edges, nodes)
    stage_identity_by_root = {
        stage_root_id: node_stage_id(nodes[stage_root_id])
        for stage_root_ids in stages_by_execution.values()
        for stage_root_id in stage_root_ids
        if stage_root_id in nodes
    }
    roots_by_identity: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for execution_id, stage_root_ids in stages_by_execution.items():
        for stage_root_id in stage_root_ids:
            canonical_stage_id = stage_identity_by_root.get(stage_root_id)
            if canonical_stage_id:
                roots_by_identity[canonical_stage_id].append(
                    (execution_id, stage_root_id)
                )
    for canonical_stage_id, owners in roots_by_identity.items():
        if len(owners) < 2:
            continue
        for execution_id, stage_root_id in owners:
            stage_identity_by_root[stage_root_id] = (
                f"distributed-stage:{digest([canonical_stage_id, execution_id])}"
            )
    roots_by_execution_and_identity: dict[tuple[str, str], list[str]] = defaultdict(list)
    for execution_id, stage_root_ids in stages_by_execution.items():
        for stage_root_id in stage_root_ids:
            canonical_stage_id = stage_identity_by_root.get(stage_root_id)
            if canonical_stage_id:
                roots_by_execution_and_identity[(execution_id, canonical_stage_id)].append(
                    stage_root_id
                )

    workers_by_stage: dict[tuple[str, str], list[str]] = defaultdict(list)
    stage_roots: dict[tuple[str, str], str | None] = {}
    stage_root_evidence: dict[tuple[str, str], list[str]] = {}
    for edge in edges:
        if edge.get("relation") != "repartition_stage_worker_execution":
            continue
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        source = nodes.get(source_id, {})
        attributes = mapping(edge.get("attributes"))
        regional_execution_id = str(attributes.get("regional_execution_id") or "")
        if not regional_execution_id:
            if source.get("kind") == "regional_execution":
                regional_execution_id = source_id
            else:
                regional_execution_id = regional_owner(source_id, stages_by_execution)
        if not regional_execution_id or target_id not in nodes:
            continue

        candidates = stages_by_execution.get(regional_execution_id, [])
        candidate_stage_ids = sorted(
            {
                stage_identity_by_root[candidate]
                for candidate in candidates
                if candidate in stage_identity_by_root
            }
        )
        stage_root_id = source_id if is_repartition_stage(source) else None
        canonical_stage_id = (
            stage_identity_by_root.get(stage_root_id or "") if stage_root_id else None
        )
        if canonical_stage_id is None and len(candidate_stage_ids) == 1:
            canonical_stage_id = candidate_stage_ids[0]
        if stage_root_id is None and canonical_stage_id:
            stage_root_id = sorted(
                roots_by_execution_and_identity.get(
                    (regional_execution_id, canonical_stage_id), []
                )
            )[0]
        key = (
            regional_execution_id,
            canonical_stage_id or "regional-fallback",
        )
        workers_by_stage[key].append(target_id)
        stage_roots[key] = stage_root_id
        stage_root_evidence[key] = sorted(
            roots_by_execution_and_identity.get(
                (regional_execution_id, canonical_stage_id or ""),
                [stage_root_id] if stage_root_id else [],
            )
        )

    execution_annotations: dict[str, dict[str, Any]] = {}
    operator_annotations: dict[str, dict[str, Any]] = {}
    stages: list[dict[str, Any]] = []
    for key in sorted(workers_by_stage):
        regional_execution_id, canonical_stage_id = key
        stage_root_id = stage_roots[key]
        regional_execution = nodes.get(regional_execution_id, {})
        region = str(mapping(regional_execution.get("attributes")).get("region") or "")
        stage_lifecycle = lifecycle_for_region(intermediate_lifecycle, region)
        lifecycle_result_sets = {
            str(item.get("result_set_id") or ""): item
            for item in stage_lifecycle.get("result_sets", [])
            if isinstance(item, Mapping) and item.get("result_set_id")
        }
        lifecycle_transfer_batches = [
            item
            for item in stage_lifecycle.get("target_replica_batches", [])
            if isinstance(item, Mapping)
        ]
        worker_ids = sorted(set(workers_by_stage[key]))
        stage_id = (
            canonical_stage_id
            if canonical_stage_id != "regional-fallback"
            else f"distributed-stage:{digest([regional_execution_id, 'regional-fallback'])}"
        )

        classified = [
            classify_worker_execution(
                nodes[worker_id],
                outgoing=outgoing,
                nodes=nodes,
            )
            for worker_id in worker_ids
        ]
        classified = [item for item in classified if item is not None]

        producer_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        consumers: list[dict[str, Any]] = []
        transfer_controls: list[dict[str, Any]] = []
        unclassified: list[dict[str, Any]] = []
        for item in classified:
            phase_kind = str(item["phase_kind"])
            if phase_kind == "partition_producer":
                producer_groups[str(item.get("input_name") or "unknown_input")].append(item)
            elif phase_kind == "partition_consumer":
                consumers.append(item)
            elif phase_kind == "partition_exchange_control":
                transfer_controls.append(item)
            else:
                unclassified.append(item)

        phases: list[dict[str, Any]] = []
        dependencies: list[dict[str, Any]] = []
        producer_phase_id = f"{stage_id}:partition-producers"
        exchange_phase_id = f"{stage_id}:partition-exchange"
        consumer_phase_id = f"{stage_id}:partition-consumers"

        producer_group_records = [
            build_producer_group(stage_id, name, items)
            for name, items in sorted(producer_groups.items())
        ]
        exchange_channels = build_exchange_channels(
            consumers,
            producer_group_records,
            lifecycle_result_sets=lifecycle_result_sets,
            lifecycle_transfer_batches=lifecycle_transfer_batches,
        )
        if producer_group_records:
            phases.append(
                {
                    "phase_id": producer_phase_id,
                    "kind": "partition_producer",
                    "label": "Partition source inputs",
                    "execution_count": sum(
                        int(group["execution_count"]) for group in producer_group_records
                    ),
                    "groups": producer_group_records,
                    "timing": summarize_timing(
                        item for items in producer_groups.values() for item in items
                    ),
                    "output": summarize_root_output(
                        item for items in producer_groups.values() for item in items
                    ),
                    "evidence_kind": "derived",
                }
            )

        intermediate_result_sets = (
            list(lifecycle_result_sets.values())
            if lifecycle_result_sets
            else summarize_intermediate_results(consumers)
        )
        if producer_group_records or consumers or transfer_controls:
            phases.append(
                {
                    "phase_id": exchange_phase_id,
                    "kind": "partition_exchange",
                    "label": "Partitioned intermediate-result exchange",
                    "distribution_mode": "partitioned_exchange",
                    "partition_key": {
                        "availability": "unavailable",
                        "reason": "not emitted explicitly by the captured plan events",
                    },
                    "input_to_result_set_mapping": summarize_exchange_source_mapping(
                        exchange_channels
                    ),
                    "intermediate_result_sets": intermediate_result_sets,
                    "artifact_lifecycle": stage_lifecycle,
                    "exchange_channels": exchange_channels,
                    "stage_measurements": stage_data_movement(
                        nodes.get(stage_root_id or "", {})
                    ),
                    "control_execution_node_ids": sorted(
                        str(item["execution_node_id"]) for item in transfer_controls
                    ),
                    "evidence_kind": "derived",
                }
            )

        if consumers:
            local_join_algorithms = sorted(
                {
                    algorithm
                    for item in consumers
                    for algorithm in item.get("local_join_algorithms", [])
                }
            )
            phases.append(
                {
                    "phase_id": consumer_phase_id,
                    "kind": "partition_consumer",
                    "label": "Read assigned partitions and join locally",
                    "execution_count": len(consumers),
                    "execution_node_ids": sorted(
                        str(item["execution_node_id"]) for item in consumers
                    ),
                    "worker_counts": count_by(consumers, "worker_host"),
                    "destination_partition_ids": sorted(
                        {
                            int(value)
                            for item in consumers
                            for value in item.get("destination_partition_ids", [])
                        }
                    ),
                    "local_join_algorithms": local_join_algorithms,
                    "timing": summarize_timing(consumers),
                    "output": summarize_root_output(consumers),
                    "reader_operator_node_ids": sorted(
                        {
                            operator_id
                            for item in consumers
                            for operator_id in item.get("reader_operator_node_ids", [])
                        }
                    ),
                    "exchange_channels": exchange_channels,
                    "join_operator_node_ids": sorted(
                        {
                            operator_id
                            for item in consumers
                            for operator_id in item.get("join_operator_node_ids", [])
                        }
                    ),
                    "evidence_kind": "derived",
                }
            )

        if producer_group_records:
            dependencies.append(
                {
                    "source_phase_id": producer_phase_id,
                    "target_phase_id": exchange_phase_id,
                    "relation": "produces_partitioned_intermediate_results",
                }
            )
        if consumers:
            dependencies.append(
                {
                    "source_phase_id": exchange_phase_id,
                    "target_phase_id": consumer_phase_id,
                    "relation": "consumed_by_local_join_executions",
                }
            )

        for item in classified:
            execution_id = str(item["execution_node_id"])
            annotation = {
                "stage_id": stage_id,
                "phase_kind": item["phase_kind"],
                "input_name": item.get("input_name"),
                "physical_relations": item.get("physical_relations", []),
                "intermediate_result_set_ids": item.get(
                    "intermediate_result_set_ids", []
                ),
                "source_partition_ids": item.get("source_partition_ids", []),
                "destination_partition_ids": item.get(
                    "destination_partition_ids", []
                ),
                "classification_method": item["classification_method"],
                "worker_host": item.get("worker_host"),
                "worker_pid": item.get("worker_pid"),
                "timing": item.get("timing"),
                "root_output": item.get("root_output"),
                "root_output_schema": item.get("root_output_schema"),
                "reader_bindings": item.get("reader_bindings", []),
                "evidence_kind": "derived",
                "evidence_refs": item["evidence_refs"],
            }
            execution_annotations[execution_id] = compact_mapping(annotation)
            reader_binding_by_operator = {
                str(binding.get("reader_operator_node_id")): binding
                for binding in item.get("reader_bindings", [])
                if binding.get("reader_operator_node_id")
            }
            for operator_id, semantic_role in item.get("operator_roles", {}).items():
                operator_annotation = {
                    "stage_id": stage_id,
                    "phase_kind": item["phase_kind"],
                    "semantic_role": semantic_role,
                    "owner_execution_node_id": execution_id,
                    "evidence_kind": "derived",
                }
                binding = reader_binding_by_operator.get(str(operator_id))
                if binding:
                    operator_annotation["exchange_binding"] = binding
                operator_annotations[str(operator_id)] = operator_annotation

        planner_counts = stage_planner_counts(nodes.get(stage_root_id or "", {}))
        worker_pipelines = build_worker_pipelines(
            stage_id,
            region,
            classified,
            lifecycle_result_sets=lifecycle_result_sets,
            lifecycle_transfer_batches=lifecycle_transfer_batches,
        )
        stage_root_attributes = mapping(
            nodes.get(stage_root_id or "", {}).get("attributes")
        )
        stage_observation_count = sum(
            max(
                1,
                int(
                    mapping(nodes.get(root_id, {}).get("attributes")).get(
                        "stage_observation_count"
                    )
                    or 1
                ),
            )
            for root_id in stage_root_evidence.get(
                key, [stage_root_id] if stage_root_id else []
            )
        )
        stage_ordinal = stage_root_attributes.get("citus_stage_ordinal")
        nesting_level = stage_root_attributes.get("citus_nesting_level")
        stage_kind = (
            "repartition_join"
            if consumers and any(item.get("local_join_algorithms") for item in consumers)
            else "repartition"
        )
        stage_record = {
            "stage_id": stage_id,
            "stage_identity_method": stage_root_attributes.get(
                "stage_identity_method", "legacy_structural_fallback"
            ),
            "stage_identity_components": stage_root_attributes.get(
                "stage_identity_components"
            ),
            "comparison_key": (
                f"region:{region or 'unknown'}/kind:{stage_kind}/"
                f"ordinal:{stage_ordinal if stage_ordinal is not None else 'unknown'}/"
                f"level:{nesting_level if nesting_level is not None else 'unknown'}"
            ),
            "kind": stage_kind,
            "label": (
                "Citus repartition join"
                if stage_kind == "repartition_join"
                else "Citus repartition stage"
            ),
            "region": region or None,
            "regional_execution_id": regional_execution_id,
            "root_operator_node_id": stage_root_id,
            "citus_stage_ordinal": stage_ordinal,
            "citus_nesting_level": nesting_level,
            "stage_binding": "exact_internal_stage" if stage_root_id else "regional_fallback",
            "stage_observation_count": max(1, stage_observation_count),
            "deduplicated_observation_count": max(
                0, stage_observation_count - 1
            ),
            "planner_counts": planner_counts,
            "observed_worker_execution_count": len(worker_ids),
            "classified_worker_execution_count": len(classified) - len(unclassified),
            "unclassified_worker_execution_node_ids": sorted(
                str(item["execution_node_id"]) for item in unclassified
            ),
            "phases": phases,
            "dependencies": dependencies,
            "worker_pipelines": worker_pipelines,
            "data_movement": stage_data_movement(nodes.get(stage_root_id or "", {})),
            "evidence_status": (
                "complete" if stage_root_id and not unclassified else "partial"
            ),
            "evidence_refs": sorted(
                {
                    regional_execution_id,
                    *stage_root_evidence.get(
                        key, [stage_root_id] if stage_root_id else []
                    ),
                }
            ),
        }
        stages.append(compact_mapping(stage_record))

    stages.sort(key=lambda stage: (str(stage.get("region") or ""), str(stage["stage_id"])))
    view = {
        "schema_version": DISTRIBUTED_STAGE_VIEW_SCHEMA_VERSION,
        "stage_count": len(stages),
        "stages": stages,
        "execution_annotations": dict(sorted(execution_annotations.items())),
        "operator_annotations": dict(sorted(operator_annotations.items())),
        "interpretation": {
            "source_of_truth": "operator_execution_graph",
            "phase_order": (
                "dependencies describe the data dependency pipeline, not measured "
                "wall-clock ordering"
            ),
            "execution_count": (
                "counts captured worker backend statements; they are not concurrency "
                "or Citus planner task counts"
            ),
            "worker_pipeline": (
                "each worker pipeline separates producer, exchange, and consumer phases; "
                "backend_sequences preserve measured statement order within one PostgreSQL PID"
            ),
            "timing": (
                "phase timing is derived from captured backend statement intervals; execution "
                "count, summed statement elapsed, occupied span, and peak overlapping "
                "statements are separate quantities"
            ),
            "data_movement": (
                "stage-level Citus sizes retain their original scope; no per-link bytes are "
                "invented when only a stage aggregate is available"
            ),
            "intermediate_results": (
                "producer prefixes and target-local replicas come from captured Citus "
                "transfer functions; reader identities come from exact "
                "read_intermediate_results calls"
            ),
            "unknowns": (
                "partition keys and transfer bytes remain unavailable unless emitted by "
                "direct evidence; no direct Seq Scan-to-reader edge is inferred across a "
                "materialized exchange"
            ),
        },
    }
    finalize_canonical_id(view, "view_id", "distributed-stage-view")
    return view


def classify_worker_execution(
    execution: Mapping[str, Any],
    *,
    outgoing: Mapping[str, list[Mapping[str, Any]]],
    nodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    execution_id = str(execution.get("id") or "")
    if not execution_id:
        return None
    attributes = mapping(execution.get("attributes"))
    query_text = str(attributes.get("query_text") or "")
    normalized = " ".join(query_text.lower().split())
    relations = [str(value) for value in attributes.get("physical_relations", [])]
    if not relations:
        relations = physical_relations(query_text)
    roots = [
        str(edge.get("target"))
        for edge in outgoing.get(execution_id, [])
        if edge.get("relation") == "actual_worker_plan"
    ]
    operator_ids = plan_descendants(roots, outgoing)
    reader_bindings = partition_reader_bindings(operator_ids, nodes)
    operator_roles, local_join_algorithms = classify_operators(
        operator_ids, nodes, normalized
    )
    result_tokens = [
        compact_mapping(token)
        for token in attributes.get("citus_intermediate_result_refs", [])
        if isinstance(token, Mapping)
    ]
    if not result_tokens:
        result_tokens = parse_intermediate_result_tokens(query_text)
    if reader_bindings:
        # Operator arguments survive query-text suppression and identify the
        # actual reader, unlike unrelated result names elsewhere in SQL.
        result_tokens = parse_intermediate_result_tokens(" ".join(sorted({
            result_id
            for binding in reader_bindings
            for result_id in binding.get("result_ids", [])
        })))
    evidence_refs = sorted(
        {
            execution_id,
            *(roots),
            *(
                [str(attributes.get("evidence_artifact_id"))]
                if attributes.get("evidence_artifact_id")
                else []
            ),
        }
    )
    base = {
        "execution_node_id": execution_id,
        "worker_host": str(
            attributes.get("worker_host") or attributes.get("worker_endpoint") or ""
        ),
        "worker_pid": str(attributes.get("worker_pid") or ""),
        "physical_relations": relations,
        "operator_roles": operator_roles,
        "local_join_algorithms": local_join_algorithms,
        "evidence_refs": evidence_refs,
        "timing": execution_timing(attributes),
        "root_output": root_output(roots, nodes),
        "root_output_schema": root_output_schema(roots, nodes),
    }
    if result_tokens or "read_intermediate_result" in normalized:
        if not reader_bindings:
            reader_ids = sorted(
                operator_id
                for operator_id, role in operator_roles.items()
                if role == "partition_reader"
            )
            if len(reader_ids) == 1 and result_tokens:
                reader_bindings = bindings_for_tokens(
                    reader_ids[0],
                    result_tokens,
                    nodes,
                    association_basis="execution_sql_fallback",
                )
        return {
            **base,
            "phase_kind": "partition_consumer",
            "intermediate_result_set_ids": sorted(
                {token["result_set_id"] for token in result_tokens}
            ),
            "source_partition_ids": sorted(
                {token["source_partition_id"] for token in result_tokens}
            ),
            "destination_partition_ids": sorted(
                {token["destination_partition_id"] for token in result_tokens}
            ),
            "intermediate_result_tokens": result_tokens,
            "reader_bindings": reader_bindings,
            "reader_operator_node_ids": sorted(
                operator_id
                for operator_id, role in operator_roles.items()
                if role == "partition_reader"
            ),
            "join_operator_node_ids": sorted(
                operator_id
                for operator_id, role in operator_roles.items()
                if role == "local_join"
            ),
            "classification_method": (
                "read_intermediate_results_function_scan"
                if any(binding.get("association_basis") == "function_scan_call"
                       for binding in reader_bindings)
                else "read_intermediate_results_sql_and_worker_plan"
            ),
        }
    if "worker_partition_query_result" in normalized or "fetch_intermediate_results" in normalized:
        return {
            **base,
            "phase_kind": "partition_exchange_control",
            "classification_method": "citus_intermediate_result_function",
        }
    if relations:
        return {
            **base,
            "phase_kind": "partition_producer",
            "input_name": relation_family(relations[0]),
            "classification_method": "physical_shard_relation_and_stage_ownership",
        }
    return {
        **base,
        "phase_kind": "unclassified",
        "classification_method": "stage_ownership_without_phase_signature",
    }


def build_producer_group(
    stage_id: str,
    input_name: str,
    items: list[Mapping[str, Any]],
) -> dict[str, Any]:
    relations = sorted(
        {
            relation
            for item in items
            for relation in item.get("physical_relations", [])
        }
    )
    output_column_counts = sorted(
        {
            int(schema["column_count"])
            for item in items
            if (schema := mapping(item.get("root_output_schema"))).get("column_count")
            is not None
        }
    )
    return {
        "group_id": f"{stage_id}:producer:{digest(input_name)}",
        "input_name": input_name,
        "execution_count": len(items),
        "execution_node_ids": sorted(str(item["execution_node_id"]) for item in items),
        "worker_counts": count_by(items, "worker_host"),
        "physical_relation_count": len(relations),
        "physical_relations": relations,
        "output_column_counts": output_column_counts,
        "timing": summarize_timing(items),
        "output": summarize_root_output(items),
        "evidence_kind": "derived",
    }


def build_worker_pipelines(
    stage_id: str,
    region: str,
    items: Iterable[Mapping[str, Any]],
    *,
    lifecycle_result_sets: Mapping[str, Mapping[str, Any]] | None = None,
    lifecycle_transfer_batches: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Build worker-local phase and backend-order views over one Citus stage."""
    by_worker: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in items:
        by_worker[str(item.get("worker_host") or "unknown-worker")].append(item)

    result = []
    for worker_host, worker_items in sorted(by_worker.items()):
        producer = [item for item in worker_items if item.get("phase_kind") == "partition_producer"]
        controls = [
            item
            for item in worker_items
            if item.get("phase_kind") == "partition_exchange_control"
        ]
        consumer = [item for item in worker_items if item.get("phase_kind") == "partition_consumer"]
        phase_records = [
            worker_phase_record(stage_id, worker_host, "partition_producer", producer),
            worker_exchange_record(
                stage_id,
                worker_host,
                producer,
                controls,
                consumer,
                lifecycle_result_sets=lifecycle_result_sets or {},
                lifecycle_transfer_batches=lifecycle_transfer_batches,
            ),
            worker_phase_record(stage_id, worker_host, "partition_consumer", consumer),
        ]
        phase_records = [record for record in phase_records if record is not None]
        phase_ids = {str(record["kind"]): str(record["phase_id"]) for record in phase_records}
        dependencies = []
        if "partition_producer" in phase_ids and "partition_exchange" in phase_ids:
            dependencies.append(
                {
                    "source_phase_id": phase_ids["partition_producer"],
                    "target_phase_id": phase_ids["partition_exchange"],
                    "relation": "produces_partitioned_intermediate_results",
                }
            )
        if "partition_exchange" in phase_ids and "partition_consumer" in phase_ids:
            dependencies.append(
                {
                    "source_phase_id": phase_ids["partition_exchange"],
                    "target_phase_id": phase_ids["partition_consumer"],
                    "relation": "consumed_by_local_join_executions",
                }
            )
        pipeline_id = f"{stage_id}:worker:{digest(worker_host)}"
        result.append(
            {
                "worker_pipeline_id": pipeline_id,
                "comparison_key": f"region:{region or 'unknown'}/worker:{worker_host}",
                "region": region or None,
                "worker_host": worker_host,
                "execution_count": len(worker_items),
                "backend_session_count": len(
                    {str(item.get("worker_pid") or "unknown") for item in worker_items}
                ),
                "phases": phase_records,
                "dependencies": dependencies,
                "backend_sequences": build_backend_sequences(pipeline_id, worker_items),
                "phase_transition": phase_transition(producer, consumer),
                "timing": summarize_timing(worker_items),
                "interpretation": (
                    "phase dependencies describe required work order; backend sequences show "
                    "measured statement order per PostgreSQL process; overlapping intervals "
                    "represent concurrency"
                ),
            }
        )
    return result


def worker_phase_record(
    stage_id: str,
    worker_host: str,
    kind: str,
    items: list[Mapping[str, Any]],
) -> dict[str, Any] | None:
    if not items:
        return None
    labels = {
        "partition_producer": "Read source shards and produce partitions",
        "partition_consumer": "Read assigned partitions and join locally",
    }
    inputs = sorted({str(item.get("input_name")) for item in items if item.get("input_name")})
    return compact_mapping(
        {
            "phase_id": f"{stage_id}:worker:{digest(worker_host)}:{kind}",
            "comparison_key": f"worker:{worker_host}/phase:{kind}",
            "kind": kind,
            "label": labels[kind],
            "execution_count": len(items),
            "execution_node_ids": ordered_execution_ids(items),
            "input_names": inputs,
            "timing": summarize_timing(items),
            "output": summarize_root_output(items),
            "evidence_kind": "derived",
        }
    )


def worker_exchange_record(
    stage_id: str,
    worker_host: str,
    producers: list[Mapping[str, Any]],
    controls: list[Mapping[str, Any]],
    consumers: list[Mapping[str, Any]],
    *,
    lifecycle_result_sets: Mapping[str, Mapping[str, Any]],
    lifecycle_transfer_batches: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    if not controls and not consumers:
        return None
    result_sets = sorted(
        {
            str(result_set)
            for item in consumers
            for result_set in item.get("intermediate_result_set_ids", [])
        }
    )
    producer_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for producer in producers:
        producer_groups[str(producer.get("input_name") or "unknown_input")].append(
            producer
        )
    local_producer_records = [
        build_producer_group(stage_id, name, items)
        for name, items in sorted(producer_groups.items())
    ]
    worker_batches = [
        item
        for item in lifecycle_transfer_batches
        if str(item.get("target_node_id") or "") == worker_host
    ]
    exchange_channels = build_exchange_channels(
        consumers,
        local_producer_records,
        lifecycle_result_sets=lifecycle_result_sets,
        lifecycle_transfer_batches=worker_batches,
    )
    transition = phase_transition(producers, consumers)
    bounded_timing = {
        "availability": transition.get("availability"),
        "basis": "bounded_between_last_producer_and_first_consumer",
        "started_at_unix": transition.get("producer_finished_at_unix"),
        "finished_at_unix": transition.get("consumer_started_at_unix"),
        "window_ms": transition.get("gap_ms"),
        "interpretation": (
            "this is an inter-phase bound, not a directly measured exchange duration"
        ),
    }
    return {
        "phase_id": f"{stage_id}:worker:{digest(worker_host)}:partition-exchange",
        "comparison_key": f"worker:{worker_host}/phase:partition_exchange",
        "kind": "partition_exchange",
        "label": "Materialized partition exchange",
        "control_execution_count": len(controls),
        "control_execution_node_ids": ordered_execution_ids(controls),
        "referenced_result_set_ids": result_sets,
        "result_set_count": len(result_sets),
        "exchange_channels": exchange_channels,
        "target_replica_batches": worker_batches,
        "destination_partition_ids": sorted(
            {
                int(channel["destination_partition_id"])
                for channel in exchange_channels
            }
        ),
        "reader_operator_node_ids": sorted(
            {
                str(operator_id)
                for channel in exchange_channels
                for operator_id in channel.get("reader_operator_node_ids", [])
            }
        ),
        "per_link_bytes": {
            "availability": "unavailable",
            "reason": "captured evidence exposes stage aggregates, not bytes per partition link",
        },
        "timing": (
            summarize_timing(controls)
            if controls
            else compact_mapping(bounded_timing)
        ),
        "evidence_kind": "derived",
    }


def build_backend_sequences(
    pipeline_id: str,
    items: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_pid: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in items:
        key = str(item.get("worker_pid") or f"unknown:{item['execution_node_id']}")
        by_pid[key].append(item)
    sequences = []
    for worker_pid, pid_items in sorted(by_pid.items()):
        ordered = sorted(pid_items, key=execution_sort_key)
        steps = []
        previous_finish: float | None = None
        for index, item in enumerate(ordered):
            timing = mapping(item.get("timing"))
            started = finite_number(timing.get("started_at_unix"))
            gap = (
                max((started - previous_finish) * 1000.0, 0.0)
                if started is not None and previous_finish is not None
                else None
            )
            steps.append(
                compact_mapping(
                    {
                        "sequence_index": index,
                        "execution_node_id": item["execution_node_id"],
                        "phase_kind": item["phase_kind"],
                        "input_name": item.get("input_name"),
                        "started_at_unix": started,
                        "finished_at_unix": timing.get("finished_at_unix"),
                        "duration_ms": timing.get("duration_ms"),
                        "gap_after_previous_ms": gap,
                    }
                )
            )
            finish = finite_number(timing.get("finished_at_unix"))
            if finish is not None:
                previous_finish = finish
        sequences.append(
            {
                "backend_sequence_id": f"{pipeline_id}:backend:{worker_pid}",
                "worker_pid": None if worker_pid.startswith("unknown:") else worker_pid,
                "execution_count": len(ordered),
                "ordered_execution_node_ids": [str(item["execution_node_id"]) for item in ordered],
                "steps": steps,
                "timing": summarize_timing(ordered),
                "ordering_basis": "captured_statement_intervals_on_one_postgresql_backend",
            }
        )
    return sequences


def phase_transition(
    producers: list[Mapping[str, Any]],
    consumers: list[Mapping[str, Any]],
) -> dict[str, Any]:
    producer_finishes = [
        value
        for item in producers
        if (value := finite_number(mapping(item.get("timing")).get("finished_at_unix")))
        is not None
    ]
    consumer_starts = [
        value
        for item in consumers
        if (value := finite_number(mapping(item.get("timing")).get("started_at_unix")))
        is not None
    ]
    if not producer_finishes or not consumer_starts:
        return {"availability": "unavailable"}
    latest_producer_finish = max(producer_finishes)
    earliest_consumer_start = min(consumer_starts)
    delta_ms = (earliest_consumer_start - latest_producer_finish) * 1000.0
    return {
        "availability": "complete",
        "producer_finished_at_unix": latest_producer_finish,
        "consumer_started_at_unix": earliest_consumer_start,
        "gap_ms": max(delta_ms, 0.0),
        "overlap_ms": max(-delta_ms, 0.0),
        "relation": (
            "producer_before_consumer" if delta_ms >= 0 else "producer_consumer_overlap"
        ),
        "interpretation": (
            "the interval between captured statements is not attributed to network or "
            "materialization without direct event evidence"
        ),
    }


def execution_timing(attributes: Mapping[str, Any]) -> dict[str, Any]:
    normalized_start = finite_number(attributes.get("normalized_started_at_unix"))
    normalized_finish = finite_number(attributes.get("normalized_finished_at_unix"))
    aligned = normalized_start is not None and normalized_finish is not None
    started = normalized_start if aligned else finite_number(attributes.get("started_at_unix"))
    finished = normalized_finish if aligned else finite_number(attributes.get("finished_at_unix"))
    if started is None or finished is None or finished < started:
        return {
            "availability": "unavailable",
            "duration_ms": finite_number(attributes.get("duration_ms")),
            "source": attributes.get("timing_source"),
        }
    alignment = mapping(attributes.get("clock_alignment"))
    return compact_mapping(
        {
            "availability": "complete",
            "started_at_unix": started,
            "finished_at_unix": finished,
            "duration_ms": (finished - started) * 1000.0,
            "source": attributes.get("timing_source") or "captured_statement_interval",
            "precision": (
                "aligned_statement_clock" if aligned else "host_local_statement_clock"
            ),
            "clock_uncertainty_ms": finite_number(alignment.get("uncertainty_ms")),
        }
    )


def summarize_timing(items: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    intervals = []
    total_items = 0
    for item in items:
        total_items += 1
        timing = mapping(item.get("timing"))
        start = finite_number(timing.get("started_at_unix"))
        finish = finite_number(timing.get("finished_at_unix"))
        if start is None or finish is None or finish < start:
            continue
        intervals.append((start, finish))
    if not intervals:
        return {
            "availability": "unavailable",
            "execution_count": total_items,
            "interval_count": 0,
        }

    events = sorted(
        [event for start, finish in intervals for event in ((start, 1), (finish, -1))],
        key=lambda event: (event[0], event[1]),
    )
    active = 0
    peak = 0
    busy_seconds = 0.0
    overlap_seconds = 0.0
    previous: float | None = None
    for timestamp, delta in events:
        if previous is not None and timestamp > previous:
            span = timestamp - previous
            if active > 0:
                busy_seconds += span
            if active > 1:
                overlap_seconds += span
        active += delta
        peak = max(peak, active)
        previous = timestamp
    work_seconds = sum(finish - start for start, finish in intervals)
    started = min(start for start, _ in intervals)
    finished = max(finish for _, finish in intervals)
    return {
        "availability": "complete" if len(intervals) == total_items else "partial",
        "execution_count": total_items,
        "interval_count": len(intervals),
        "started_at_unix": started,
        "finished_at_unix": finished,
        "wall_span_ms": (finished - started) * 1000.0,
        "summed_execution_ms": work_seconds * 1000.0,
        "busy_span_ms": busy_seconds * 1000.0,
        "average_concurrency": work_seconds / busy_seconds if busy_seconds else 0.0,
        "peak_concurrency": peak,
        "overlapped_busy_ms": overlap_seconds * 1000.0,
        "interpretation": (
            "summed execution time may exceed wall span when backend statements overlap"
        ),
    }


def root_output(
    roots: Iterable[str],
    nodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    records = []
    for root_id in roots:
        properties = mapping(mapping(nodes.get(root_id, {})).get("attributes"))
        properties = mapping(properties.get("properties"))
        row_measurement = plan_row_measurement(properties)
        records.append(
            compact_mapping(
                {
                    "root_operator_node_id": root_id,
                    "actual_rows": row_measurement.get("actual_rows_per_loop"),
                    "actual_rows_per_loop": row_measurement.get("actual_rows_per_loop"),
                    "actual_loops": row_measurement.get("actual_loops"),
                    "effective_rows_total": row_measurement.get("effective_rows_total"),
                    "row_accounting_scope": row_measurement.get("row_accounting_scope"),
                    "parallel_detail_policy": row_measurement.get(
                        "parallel_detail_policy"
                    ),
                    "parallel_worker_detail_count": row_measurement.get(
                        "parallel_worker_detail_count"
                    ),
                    "plan_rows": finite_number(properties.get("Plan Rows")),
                    "plan_width_bytes": finite_number(properties.get("Plan Width")),
                    "temp_written_blocks": finite_number(properties.get("Temp Written Blocks")),
                    "temp_read_blocks": finite_number(properties.get("Temp Read Blocks")),
                }
            )
        )
    observed = [
        record for record in records if record.get("effective_rows_total") is not None
    ]
    return {
        "availability": "complete" if records and len(observed) == len(records) else (
            "partial" if observed else "unavailable"
        ),
        "root_count": len(records),
        "observed_root_count": len(observed),
        "actual_rows_sum": sum(
            float(record["effective_rows_total"]) for record in observed
        ),
        "effective_rows_total_sum": sum(
            float(record["effective_rows_total"]) for record in observed
        ),
        "root_measurements": records,
        "scope": "worker_statement_plan_root",
        "evidence_kind": "observed",
        "row_accounting": (
            "Actual Rows is multiplied by Actual Loops; parent operator summaries "
            "are used without adding Workers detail again"
        ),
    }


def root_output_schema(
    roots: Iterable[str],
    nodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    column_counts = []
    for root_id in roots:
        properties = mapping(mapping(nodes.get(root_id, {})).get("attributes"))
        properties = mapping(properties.get("properties"))
        output = properties.get("Output")
        if isinstance(output, list):
            column_counts.append(len(output))
    unique_counts = sorted(set(column_counts))
    return {
        "availability": (
            "complete" if column_counts and len(unique_counts) == 1 else
            "partial" if column_counts else
            "unavailable"
        ),
        "column_count": unique_counts[0] if len(unique_counts) == 1 else None,
        "observed_column_counts": unique_counts,
        "source": "worker_statement_plan_root_output",
        "evidence_kind": "observed",
    }


def summarize_root_output(items: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    outputs = [mapping(item.get("root_output")) for item in items]
    observed = [output for output in outputs if output.get("availability") != "unavailable"]
    return {
        "availability": "complete" if outputs and len(observed) == len(outputs) else (
            "partial" if observed else "unavailable"
        ),
        "execution_count": len(outputs),
        "observed_execution_count": len(observed),
        "actual_rows_sum": sum(
            float(output.get("actual_rows_sum") or 0.0) for output in observed
        ),
        "scope": "sum_of_worker_statement_plan_roots",
        "evidence_kind": "derived_from_observed_plan_roots",
        "interpretation": (
            "this is not network bytes and must not be interpreted as a conserved transfer"
        ),
    }


def stage_data_movement(stage_root: Mapping[str, Any]) -> dict[str, Any]:
    attributes = mapping(stage_root.get("attributes"))
    properties = mapping(attributes.get("properties"))
    distributed = mapping(properties.get("Distributed Query"))
    job = mapping(distributed.get("Job"))
    intermediate_text = str(attributes.get("intermediate_data_size") or "")
    received_text = str(job.get("Tuple data received from nodes") or "")
    return {
        "materialized_intermediate_result": byte_measurement(
            intermediate_text,
            source="citus_explain_intermediate_data_size",
            scope="regional_repartition_stage",
        ),
        "tuple_data_received_from_nodes": byte_measurement(
            received_text,
            source="citus_explain_tuple_data_received_from_nodes",
            scope="regional_repartition_stage",
        ),
        "stage_output_rows": row_measurement(
            properties,
            source="regional_explain_analyze_stage_root",
            scope="regional_repartition_stage_root",
        ),
        "per_worker_transfer": {
            "availability": "unavailable",
            "reason": "captured Citus plan reports stage aggregates, not bytes per worker link",
        },
        "per_partition_transfer": {
            "availability": "unavailable",
            "reason": "captured evidence has partition identities but not per-partition bytes",
        },
    }


def byte_measurement(value: str, *, source: str, scope: str) -> dict[str, Any]:
    parsed = parse_byte_size(value)
    if parsed is None:
        return {"availability": "unavailable", "source": source, "scope": scope}
    return {
        "availability": "complete",
        "value": parsed,
        "unit": "bytes",
        "display_value": value,
        "source": source,
        "scope": scope,
        "evidence_kind": "observed",
    }


def scalar_measurement(
    value: Any,
    *,
    unit: str,
    source: str,
    scope: str,
) -> dict[str, Any]:
    parsed = finite_number(value)
    if parsed is None:
        return {"availability": "unavailable", "source": source, "scope": scope}
    return {
        "availability": "complete",
        "value": parsed,
        "unit": unit,
        "source": source,
        "scope": scope,
        "evidence_kind": "observed",
    }


def row_measurement(
    properties: Mapping[str, Any], *, source: str, scope: str
) -> dict[str, Any]:
    measurement = plan_row_measurement(properties)
    if measurement.get("effective_rows_total") is None:
        return {"availability": "unavailable", "source": source, "scope": scope}
    return {
        **measurement,
        "value": measurement["effective_rows_total"],
        "unit": "rows",
        "source": source,
        "scope": scope,
        "evidence_kind": "derived_from_observed_plan_node",
    }


def parse_byte_size(value: str) -> int | None:
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?b|bytes?)\s*", value, re.I)
    if not match:
        return None
    multipliers = {
        "b": 1,
        "byte": 1,
        "bytes": 1,
        "kb": 1024,
        "mb": 1024**2,
        "gb": 1024**3,
        "tb": 1024**4,
    }
    return round(float(match.group(1)) * multipliers[match.group(2).lower()])


def ordered_execution_ids(items: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(item["execution_node_id"]) for item in sorted(items, key=execution_sort_key)]


def execution_sort_key(item: Mapping[str, Any]) -> tuple[float, float, str]:
    timing = mapping(item.get("timing"))
    return (
        finite_number(timing.get("started_at_unix")) or float("inf"),
        finite_number(timing.get("finished_at_unix")) or float("inf"),
        str(item.get("execution_node_id") or ""),
    )


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def summarize_intermediate_results(
    consumers: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_set: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for consumer in consumers:
        for token in consumer.get("intermediate_result_tokens", []):
            by_set[str(token["result_set_id"])].append(token)
    return [
        {
            "result_set_id": result_set_id,
            "source_partition_ids": sorted(
                {int(token["source_partition_id"]) for token in tokens}
            ),
            "destination_partition_ids": sorted(
                {int(token["destination_partition_id"]) for token in tokens}
            ),
            "reference_count": len(tokens),
            "evidence_kind": "observed",
        }
        for result_set_id, tokens in sorted(by_set.items())
    ]


def partition_reader_bindings(
    operator_ids: Iterable[str],
    nodes: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    bindings = []
    for operator_id in operator_ids:
        properties = mapping(mapping(nodes.get(operator_id, {})).get("attributes"))
        properties = mapping(properties.get("properties"))
        if str(properties.get("Node Type") or "") != "Function Scan":
            continue
        function_call = str(
            properties.get("Function Call") or properties.get("Function Name") or ""
        )
        if "read_intermediate_result" not in function_call.lower():
            continue
        tokens = parse_intermediate_result_tokens(function_call)
        if not tokens:
            continue
        bindings.extend(
            bindings_for_tokens(
                operator_id,
                tokens,
                nodes,
                association_basis="function_scan_call",
            )
        )
    return sorted(
        bindings,
        key=lambda item: (
            str(item.get("result_set_id") or ""),
            int(item.get("destination_partition_id") or -1),
            str(item.get("reader_operator_node_id") or ""),
        ),
    )


def bindings_for_tokens(
    operator_id: str,
    tokens: Iterable[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    *,
    association_basis: str,
) -> list[dict[str, Any]]:
    by_channel: dict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for token in tokens:
        result_set_id = str(token.get("result_set_id") or "")
        destination = token.get("destination_partition_id")
        if not result_set_id or not isinstance(destination, int):
            continue
        by_channel[(result_set_id, destination)].append(token)

    properties = mapping(mapping(nodes.get(operator_id, {})).get("attributes"))
    properties = mapping(properties.get("properties"))
    output = properties.get("Output")
    output_column_count = len(output) if isinstance(output, list) else None
    alias = str(properties.get("Alias") or "") or None
    return [
        compact_mapping(
            {
                "channel_id": f"exchange-channel:{digest([result_set_id, destination])}",
                "reader_operator_node_id": operator_id,
                "reader_alias": alias,
                "result_set_id": result_set_id,
                "source_partition_ids": sorted(
                    {
                        int(token["source_partition_id"])
                        for token in channel_tokens
                    }
                ),
                "result_ids": sorted(
                    {
                        str(token["result_id"])
                        for token in channel_tokens
                        if token.get("result_id")
                    }
                ),
                "source_partition_count": len(
                    {
                        int(token["source_partition_id"])
                        for token in channel_tokens
                    }
                ),
                "destination_partition_id": destination,
                "output_column_count": output_column_count,
                "association_basis": association_basis,
                "evidence_kind": "observed",
                "evidence_refs": [operator_id],
            }
        )
        for (result_set_id, destination), channel_tokens in sorted(by_channel.items())
    ]


def build_exchange_channels(
    consumers: Iterable[Mapping[str, Any]],
    producer_groups: list[Mapping[str, Any]],
    *,
    lifecycle_result_sets: Mapping[str, Mapping[str, Any]] | None = None,
    lifecycle_transfer_batches: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    exact_result_sets = lifecycle_result_sets or {}
    replica_batches = list(lifecycle_transfer_batches)
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for consumer in consumers:
        execution_id = str(consumer.get("execution_node_id") or "")
        bindings = [
            dict(binding)
            for binding in consumer.get("reader_bindings", [])
            if isinstance(binding, Mapping)
        ]
        if not bindings:
            bindings = [
                {
                    **binding,
                    "reader_operator_node_id": None,
                    "association_basis": "execution_sql_only",
                }
                for binding in bindings_for_tokens(
                    execution_id,
                    consumer.get("intermediate_result_tokens", []),
                    {},
                    association_basis="execution_sql_only",
                )
            ]
        for binding in bindings:
            result_set_id = str(binding.get("result_set_id") or "")
            destination = binding.get("destination_partition_id")
            if not result_set_id or not isinstance(destination, int):
                continue
            binding["consumer_execution_node_id"] = execution_id
            binding["consumer_worker_host"] = consumer.get("worker_host")
            grouped[(result_set_id, destination)].append(binding)

    result = []
    for (result_set_id, destination), bindings in sorted(grouped.items()):
        output_counts = {
            int(binding["output_column_count"])
            for binding in bindings
            if isinstance(binding.get("output_column_count"), int)
        }
        shape_candidates = [
            group
            for group in producer_groups
            if len(output_counts) == 1
            and next(iter(output_counts)) in group.get("output_column_counts", [])
        ]
        exact_result_set = mapping(exact_result_sets.get(result_set_id))
        exact_input_name = exact_result_set.get("input_name")
        exact_groups = [
            group
            for group in producer_groups
            if exact_input_name and group.get("input_name") == exact_input_name
        ]
        if exact_result_set:
            source_association = compact_mapping(
                {
                    "availability": "complete",
                    "input_name": exact_input_name,
                    "producer_group_id": (
                        exact_groups[0].get("group_id") if len(exact_groups) == 1 else None
                    ),
                    "producer_result_set_id": result_set_id,
                    "method": "exact_worker_partition_query_result_prefix",
                    "evidence_kind": "observed",
                    "evidence_refs": exact_result_set.get("evidence_refs"),
                }
            )
        elif len(shape_candidates) == 1:
            source_association = {
                "availability": "partial",
                "input_name": shape_candidates[0].get("input_name"),
                "producer_group_id": shape_candidates[0].get("group_id"),
                "method": "unique_output_column_count",
                "evidence_kind": "derived",
            }
        else:
            source_association = {
                "availability": "unavailable",
                "reason": "no exact producer result-set identity was retained",
            }
        consumer_hosts = sorted(
            {
                str(binding["consumer_worker_host"])
                for binding in bindings
                if binding.get("consumer_worker_host")
            }
        )
        matching_batches = [
            batch
            for batch in replica_batches
            if (
                str(batch.get("result_set_id") or "") == result_set_id
                or result_set_id
                in {str(value) for value in batch.get("result_set_ids", [])}
            )
            and batch.get("destination_partition_id") == destination
            and (
                not consumer_hosts
                or str(batch.get("target_node_id") or "") in consumer_hosts
            )
        ]
        source_partitions = sorted(
            {
                int(partition_id)
                for binding in bindings
                for partition_id in binding.get("source_partition_ids", [])
            }
        )
        result.append(
            {
                "channel_id": f"exchange-channel:{digest([result_set_id, destination])}",
                "comparison_key": (
                    f"input:{source_association.get('input_name') or 'unknown'}/"
                    f"destination:{destination}/"
                    f"target:{','.join(consumer_hosts) or 'unknown'}"
                ),
                "result_set_id": result_set_id,
                "destination_partition_id": destination,
                "source_partition_ids": source_partitions,
                "source_partition_count": len(source_partitions),
                "consumer_execution_node_ids": sorted(
                    {
                        str(binding["consumer_execution_node_id"])
                        for binding in bindings
                        if binding.get("consumer_execution_node_id")
                    }
                ),
                "consumer_worker_hosts": consumer_hosts,
                "reader_operator_node_ids": sorted(
                    {
                        str(binding["reader_operator_node_id"])
                        for binding in bindings
                        if binding.get("reader_operator_node_id")
                    }
                ),
                "reader_aliases": sorted(
                    {
                        str(binding["reader_alias"])
                        for binding in bindings
                        if binding.get("reader_alias")
                    }
                ),
                "reader_bindings": bindings,
                "output_column_counts": sorted(output_counts),
                "source_association": source_association,
                "artifact_lifecycle": {
                    "source_fragment_set": (
                        {
                            "availability": "complete",
                            "result_set_id": result_set_id,
                            "producer_event_count": exact_result_set.get(
                                "producer_event_count"
                            ),
                            "evidence_kind": "observed",
                        }
                        if exact_result_set
                        else {"availability": "unavailable"}
                    ),
                    "target_local_replicas": {
                        "availability": "complete" if matching_batches else "unavailable",
                        "transfer_batch_ids": [
                            str(batch.get("transfer_batch_id"))
                            for batch in matching_batches
                            if batch.get("transfer_batch_id")
                        ],
                        "fetch_event_count": sum(
                            int(batch.get("fetch_event_count") or 0)
                            for batch in matching_batches
                        ),
                        "target_node_ids": sorted(
                            {
                                str(batch.get("target_node_id"))
                                for batch in matching_batches
                                if batch.get("target_node_id")
                            }
                        ),
                        "identity_basis": "exact_fetch_intermediate_results_argument",
                        "evidence_kind": "observed" if matching_batches else "unavailable",
                    },
                    "reader": {
                        "availability": "complete",
                        "operator_node_ids": sorted(
                            {
                                str(binding["reader_operator_node_id"])
                                for binding in bindings
                                if binding.get("reader_operator_node_id")
                            }
                        ),
                        "identity_basis": "exact_read_intermediate_results_argument",
                        "evidence_kind": "observed",
                    },
                },
                "transfer_bytes": channel_transfer_bytes(
                    matching_batches,
                    result_set_id=result_set_id,
                    destination_partition_id=destination,
                ),
                "identity_evidence_kind": "observed",
                "evidence_kind": "derived",
            }
        )
    return result


def channel_transfer_bytes(
    batches: Iterable[Mapping[str, Any]],
    *,
    result_set_id: str,
    destination_partition_id: int,
) -> dict[str, Any]:
    records = list(batches)
    if not records:
        return {
            "availability": "unavailable",
            "reason": "no matching Citus fetch batch was observed",
        }

    # A scalar fetch result measures the complete batch. It can be assigned to
    # one channel only when that batch contains no other result set or target.
    exclusive = []
    for batch in records:
        result_set_ids = {
            str(value) for value in batch.get("result_set_ids", []) if value
        }
        if not result_set_ids and batch.get("result_set_id"):
            result_set_ids = {str(batch["result_set_id"])}
        destination_ids = {
            int(number)
            for value in batch.get("destination_partition_ids", [])
            if (number := finite_number(value)) is not None
        }
        destination_number = finite_number(batch.get("destination_partition_id"))
        destination = int(destination_number) if destination_number is not None else None
        if not destination_ids and destination is not None:
            destination_ids = {destination}
        if result_set_ids == {result_set_id} and destination_ids == {
            destination_partition_id
        }:
            exclusive.append(batch)
    values = [
        finite_number(mapping(batch.get("transfer_bytes")).get("value"))
        for batch in exclusive
        if mapping(batch.get("transfer_bytes")).get("availability") == "observed"
    ]
    observed = [value for value in values if value is not None]
    if len(exclusive) == len(records) and len(observed) == len(records):
        return {
            "availability": "complete",
            "value": sum(observed),
            "unit": "bytes",
            "measurement_kind": "observed",
            "semantics": CITUS_FETCH_BATCH_BYTE_SEMANTICS,
            "batch_count": len(records),
        }
    return {
        "availability": "partial" if observed else "unavailable",
        "value": sum(observed) if observed else None,
        "unit": "bytes",
        "measurement_kind": "observed",
        "semantics": CITUS_FETCH_BATCH_BYTE_SEMANTICS,
        "observed_exclusive_batch_count": len(observed),
        "matching_batch_count": len(records),
        "reason": (
            "one or more direct byte measurements cover a mixed Citus fetch batch and "
            "cannot be attributed exactly to this channel"
        ),
    }


def lifecycle_for_region(
    lifecycle: Mapping[str, Any] | None,
    region: str,
) -> dict[str, Any]:
    if not isinstance(lifecycle, Mapping):
        return {}
    result_sets = [
        item
        for item in lifecycle.get("result_sets", [])
        if isinstance(item, Mapping) and str(item.get("region") or "") == region
    ]
    target_replica_batches = [
        item
        for item in lifecycle.get("target_replica_batches", [])
        if isinstance(item, Mapping) and str(item.get("region") or "") == region
    ]
    produced_fragments = region_items(lifecycle, "produced_fragments", region)
    transfer_attempts = region_items(lifecycle, "transfer_attempts", region)
    materialized_replicas = region_items(lifecycle, "materialized_replicas", region)
    if not result_sets and not target_replica_batches and not produced_fragments:
        return {}
    return {
        "schema_version": lifecycle.get("schema_version"),
        "region": region,
        "result_set_count": len(result_sets),
        "target_replica_batch_count": len(target_replica_batches),
        "result_sets": result_sets,
        "produced_fragments": produced_fragments,
        "transfer_attempts": transfer_attempts,
        "materialized_replicas": materialized_replicas,
        "target_replica_batches": target_replica_batches,
        "interpretation": lifecycle.get("interpretation") or {},
        "evidence_kind": "observed",
    }


def region_items(
    lifecycle: Mapping[str, Any], key: str, region: str
) -> list[Mapping[str, Any]]:
    return [
        item
        for item in lifecycle.get(key, [])
        if isinstance(item, Mapping) and str(item.get("region") or "") == region
    ]


def summarize_exchange_source_mapping(
    channels: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    records = list(channels)
    mapped = [
        channel
        for channel in records
        if mapping(channel.get("source_association")).get("input_name")
    ]
    return {
        "availability": (
            "complete" if records and len(mapped) == len(records) else
            "partial" if mapped else
            "unavailable"
        ),
        "mapped_channel_count": len(mapped),
        "channel_count": len(records),
        "method": (
            "exact_producer_result_set_prefix_with_shape_fallback"
        ),
        "interpretation": (
            "result-set identities come from producer and reader function arguments when "
            "available; output arity is used only as a legacy fallback"
        ),
    }


def classify_operators(
    operator_ids: Iterable[str],
    nodes: Mapping[str, Mapping[str, Any]],
    normalized_query: str,
) -> tuple[dict[str, str], list[str]]:
    roles: dict[str, str] = {}
    join_algorithms: set[str] = set()
    operator_ids = list(operator_ids)
    consumer = (
        "read_intermediate_result" in normalized_query
        or bool(partition_reader_bindings(operator_ids, nodes))
    )
    for operator_id in operator_ids:
        properties = mapping(mapping(nodes.get(operator_id, {})).get("attributes"))
        properties = mapping(properties.get("properties"))
        node_type = str(properties.get("Node Type") or "")
        property_text = str(json_value(properties)).lower()
        if (
            consumer
            and node_type == "Function Scan"
            and "read_intermediate_result" in property_text
        ):
            roles[operator_id] = "partition_reader"
        elif consumer and node_type == "Sort":
            roles[operator_id] = "partition_sort"
        elif consumer and (node_type.endswith("Join") or node_type == "Nested Loop"):
            roles[operator_id] = "local_join"
            join_algorithms.add(node_type)
        elif not consumer and (node_type.endswith("Scan") or node_type == "Values Scan"):
            roles[operator_id] = "source_scan"
        else:
            roles[operator_id] = (
                "partition_consumer_operator" if consumer else "partition_producer_operator"
            )
    return roles, sorted(join_algorithms)


def parse_intermediate_result_tokens(query_text: str) -> list[dict[str, Any]]:
    return [
        {
            "result_id": match.group(0),
            "result_set_id": f"repartition_{match.group(1)}",
            "source_partition_id": int(match.group(2)),
            "destination_partition_id": int(match.group(3)),
        }
        for match in _INTERMEDIATE_RESULT_RE.finditer(query_text)
    ]


def physical_relations(query_text: str) -> list[str]:
    return sorted(
        {
            ".".join(part for part in match.groups() if part)
            for match in _PHYSICAL_RELATION_RE.finditer(query_text)
        }
    )


def relation_family(relation: str) -> str:
    return re.sub(r"_\d+$", "", relation.rsplit(".", 1)[-1])


def plan_descendants(
    roots: Iterable[str],
    outgoing: Mapping[str, list[Mapping[str, Any]]],
) -> list[str]:
    visited: set[str] = set()
    stack = list(roots)
    while stack:
        node_id = stack.pop()
        if node_id in visited:
            continue
        visited.add(node_id)
        stack.extend(
            str(edge.get("target"))
            for edge in outgoing.get(node_id, [])
            if edge.get("relation") == "plan_child"
        )
    return sorted(visited)


def stage_planner_counts(stage_root: Mapping[str, Any]) -> dict[str, int]:
    properties = mapping(mapping(stage_root.get("attributes")).get("properties"))
    distributed = mapping(properties.get("Distributed Query"))
    job = mapping(distributed.get("Job"))
    dependent_jobs = job.get("Dependent Jobs")
    dependent_jobs = dependent_jobs if isinstance(dependent_jobs, list) else []
    counts: Counter[str] = Counter()
    for dependent_job in dependent_jobs:
        if not isinstance(dependent_job, Mapping):
            continue
        for source_name, target_name in (
            ("Map Task Count", "map_task_count"),
            ("Merge Task Count", "merge_task_count"),
        ):
            value = dependent_job.get(source_name)
            if isinstance(value, int) and not isinstance(value, bool):
                counts[target_name] += value
    final_count = job.get("Task Count")
    if isinstance(final_count, int) and not isinstance(final_count, bool):
        counts["task_count"] = final_count
    return {name: int(value) for name, value in counts.items() if value > 0}


def internal_stages_by_execution(
    edges: Iterable[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.get("relation") != "citus_internal_stage_plan":
            continue
        target = str(edge.get("target") or "")
        if is_repartition_stage(nodes.get(target, {})):
            result[str(edge.get("source") or "")].append(target)
    return {key: sorted(set(value)) for key, value in result.items()}


def regional_owner(
    stage_id: str,
    stages_by_execution: Mapping[str, list[str]],
) -> str:
    owners = [
        execution_id
        for execution_id, stage_ids in stages_by_execution.items()
        if stage_id in stage_ids
    ]
    return owners[0] if len(owners) == 1 else ""


def is_repartition_stage(node: Mapping[str, Any]) -> bool:
    attributes = mapping(node.get("attributes"))
    return attributes.get("citus_stage_role") == "repartition_materialization"


def edge_index(
    edges: Iterable[Mapping[str, Any]], key: str
) -> dict[str, list[Mapping[str, Any]]]:
    result: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for edge in edges:
        result[str(edge.get(key) or "")].append(edge)
    for values in result.values():
        values.sort(key=lambda edge: str(edge.get("id") or ""))
    return result


def count_by(items: Iterable[Mapping[str, Any]], key: str) -> dict[str, int]:
    counts = Counter(str(item.get(key) or "unknown") for item in items)
    return dict(sorted(counts.items()))


def mapping(value: Any) -> Mapping[str, Any]:
    if type(value) is dict:
        return value
    return value if isinstance(value, Mapping) else {}


def compact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key if type(key) is str else str(key): json_value(nested)
        for key, nested in value.items()
        if nested is not None
    }
