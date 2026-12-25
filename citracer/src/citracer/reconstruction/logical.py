from __future__ import annotations

from citracer.reconstruction.fdw_identity import fdw_branch_regions

import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.artifacts import ARTIFACT_ID_KEY, GAC_ARTIFACT_ID_KEY
from citracer.core.data_volume import CITUS_BROADCAST_READ_OBSERVATION_KIND
from citracer.reconstruction.correlation import resolve_bipartite
from citracer.core.model import GraphBuilder, TraceContractError, canonical_json, digest
from citracer.reconstruction.plans import (
    SHARD_ID_KEYS,
    TASK_ID_KEYS,
    TASK_SQL_KEYS,
    correlation_sql_hash,
    WORKER_KEYS,
    add_plan,
    declared_task_counts,
    distributed_subplans,
    first_text,
    plan_root,
    planned_task_count,
    record_list,
    required_text,
    task_identity,
    task_instances,
)
from citracer.core.sql import normalize_sql, sql_hash, trace_identity_matches
from citracer.core.units import parse_byte_size
from citracer.reconstruction.repartition_tasks import (
    merge_task_identity,
    resolve_merge_tasks,
    unlisted_repartition_jobs,
)
from citracer.reconstruction.stage_identity import build_citus_stage_identity

LOGICAL_SCHEMA_VERSION = "citracer-operator-execution-graph-v1"
REGION_KEYS = ("Region", "region", "FDW Region", "fdw_region")


def build_logical_graph(bundle: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(bundle, Mapping):
        raise TraceContractError("trace bundle must be an object")
    trace_token = required_text(bundle, "trace_token")
    capture_membership_token = first_text(bundle, ("capture_membership_token",))
    regional_records = record_list(bundle.get("regional_plans"), "regional_plans")
    worker_records = record_list(bundle.get("worker_actual_plans"), "worker_actual_plans")
    logical_regions = logical_regions_from_capture(bundle, regional_records)
    gac_root = plan_root(bundle.get("gac_plan"))
    if gac_root is None:
        raise TraceContractError("gac_plan must contain one EXPLAIN JSON Plan")

    graph = GraphBuilder()
    query_timing = bundle.get("query_timing")
    if not isinstance(query_timing, Mapping):
        query_timing = {}
    trace_id = graph.add_node(
        "trace",
        f"trace:{trace_token}",
        {
            "trace_token": trace_token,
            "query_run_id": str(bundle.get("query_run_id") or trace_token),
            "schema_version": LOGICAL_SCHEMA_VERSION,
            "executor_timing": bundle.get("executor_timing"),
            "settings_snapshot_id": bundle.get("settings_snapshot_id"),
            "effective_settings": bundle.get("effective_settings") or {},
            "started_at_unix": query_timing.get("gac_started_at_unix"),
            "finished_at_unix": query_timing.get("gac_finished_at_unix"),
            "normalized_started_at_unix": query_timing.get(
                "normalized_gac_started_at_unix"
            ),
            "normalized_finished_at_unix": query_timing.get(
                "normalized_gac_finished_at_unix"
            ),
            "duration_ms": query_timing.get("gac_duration_ms"),
            "timing_source": query_timing.get("source"),
        },
    )
    gac_artifact_id = str(bundle.get(GAC_ARTIFACT_ID_KEY) or "") or None
    gac_root_id, gac_operators = add_plan(
        graph,
        gac_root,
        kind="gac_operator",
        scope="gac",
        evidence_artifact_id=gac_artifact_id,
    )
    graph.add_edge(trace_id, gac_root_id, "gac_plan")
    network_measurements_by_branch = add_fdw_network_observation_nodes(
        graph, trace_id, trace_token, bundle
    )

    executions_by_session: dict[tuple[str, str], list[str]] = defaultdict(list)
    repartition_execution_ids: set[str] = set()
    regional_entries: list[dict[str, Any]] = []
    tasks_by_session: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    task_owner_ids_by_session: dict[tuple[str, str], list[str]] = defaultdict(list)
    task_identities: dict[tuple[str, str], set[str]] = defaultdict(set)
    internal_stage_roots: dict[str, list[str]] = defaultdict(list)
    unlisted_jobs_by_execution: dict[str, list[dict[str, Any]]] = {}

    for record_ordinal, record in enumerate(sorted(regional_records, key=canonical_json)):
        evidence_artifact_id = str(record.get(ARTIFACT_ID_KEY) or "") or None
        region = normalize_region(required_text(record, "region", aliases=("fdw_region",)))
        global_pid = required_text(record, "global_pid")
        application_name = required_text(record, "application_name")
        capture_trace_id = first_text(record, ("capture_trace_id",))
        capture_window_id = first_text(record, ("capture_window_id",))
        application_matches = trace_identity_matches(application_name, trace_token)
        capture_window_matches = bool(
            capture_membership_token
            and capture_window_id == capture_membership_token
        )
        if (
            not application_matches
            and not trace_identity_matches(capture_trace_id, trace_token)
            and not capture_window_matches
        ):
            raise TraceContractError(
                "regional execution lacks trace or bounded capture membership: "
                f"region={region!r}, global_pid={global_pid!r}"
            )
        source_sql = required_text(
            record, "source_remote_sql", aliases=("remote_sql", "source_sql", "query_text")
        )
        root = plan_root(record.get("plan"))
        if root is None:
            raise TraceContractError(
                f"regional plan for region={region!r}, global_pid={global_pid!r} has no Plan"
            )
        source_hash = sql_hash(source_sql)
        plan_fingerprint = digest(root)
        session_key = (region, global_pid)
        coordinator_endpoint = first_text(record, ("coordinator_endpoint",))
        unlisted_repartition = sum(
            count for _, count in declared_task_counts(root, unlisted_repartition_only=True)
        )
        execution_id = graph.add_node(
            "regional_execution",
            (
                f"regional:{region}:{global_pid}:{source_hash}:"
                f"{plan_fingerprint}:{record_ordinal}"
            ),
            {
                "schema_version": record.get("schema_version"),
                "source": record.get("source"),
                "settings_snapshot_id": record.get("settings_snapshot_id"),
                "effective_settings": record.get("effective_settings") or {},
                "executor_timing": record.get("executor_timing"),
                "parent_link_status": record.get("parent_link_status"),
                "backend_started_at_unix": record.get("backend_started_at_unix"),
                "region": region,
                "global_pid": global_pid,
                "global_pids": list(record.get("global_pids") or [global_pid]),
                "global_pid_correlation_method": first_text(
                    record, ("global_pid_correlation_method",)
                ),
                "regional_statement_ordinal": record_ordinal,
                "regional_statement_instance_id": first_text(
                    record, ("regional_statement_instance_id",)
                ) or None,
                "backend_lineage_id": record.get("backend_lineage_id"),
                "backend_statement_sequence": record.get(
                    "backend_statement_sequence"
                ),
                "parent_backend_statement_sequence": record.get(
                    "parent_backend_statement_sequence"
                ),
                "fdw_cursor_number": record.get("fdw_cursor_number"),
                "coordinator_pid": first_text(record, ("coordinator_pid",)),
                "application_name": application_name,
                "capture_trace_id": capture_trace_id or None,
                "capture_window_id": capture_window_id or None,
                "source_remote_sql": source_sql,
                "started_at_unix": record.get("started_at_unix"),
                "finished_at_unix": record.get("finished_at_unix"),
                "normalized_started_at_unix": record.get("normalized_started_at_unix"),
                "normalized_finished_at_unix": record.get("normalized_finished_at_unix"),
                "clock_alignment": record.get("clock_alignment"),
                "duration_ms": record.get("duration_ms"),
                "timing_source": first_text(record, ("timing_source",)),
                "activity_interval": record.get("activity_interval"),
                "evidence_artifact_id": evidence_artifact_id,
                "planned_task_count": planned_task_count(root),
                **({"unlisted_repartition_tasks": unlisted_repartition} if unlisted_repartition else {}),
            },
        )
        executions_by_session[session_key].append(execution_id)
        if unlisted_repartition:
            unlisted_jobs_by_execution[execution_id] = unlisted_repartition_jobs(root)
        root_id, operator_ids = add_plan(
            graph,
            root,
            kind="regional_operator",
            # Equal measured plans can belong to distinct statement executions.
            scope=f"regional:{execution_id}",
            evidence_artifact_id=evidence_artifact_id,
        )
        annotate_regional_plan_root(
            graph,
            root_id,
            region=region,
            role="regional_finalization",
        )
        graph.add_edge(execution_id, root_id, "regional_plan")
        subplans = distributed_subplans(root)
        seen_stage_ids: dict[str, str] = {}
        retained_stage_ordinal = 0
        for observed_stage_ordinal, stage in enumerate(
            record.get("citus_internal_stage_plans") or []
        ):
            if not isinstance(stage, Mapping):
                continue
            stage_root = plan_root(stage.get("plan"))
            if stage_root is None:
                continue
            stage_role = citus_internal_stage_role(stage_root)
            if stage_role == "repartition_materialization":
                repartition_execution_ids.add(execution_id)
            subplan = (
                subplans[retained_stage_ordinal]
                if retained_stage_ordinal < len(subplans)
                else {}
            )
            identity = build_citus_stage_identity(
                region=region,
                regional_global_pid=global_pid,
                stage_plan=stage_root,
                stage_record=stage,
                stage_type=stage_role,
                parent_custom_scan_path=None,
                subplan={},
            )
            canonical_stage_id = str(identity["stage_id"])
            if canonical_stage_id in seen_stage_ids:
                retained_stage_root_id = seen_stage_ids[canonical_stage_id]
                retained_attributes = graph.nodes[retained_stage_root_id]["attributes"]
                retained_attributes["stage_observation_count"] = int(
                    retained_attributes.get("stage_observation_count") or 1
                ) + 1
                graph.issue(
                    "duplicate_citus_stage_observation",
                    region=region,
                    global_pid=global_pid,
                    canonical_stage_id=canonical_stage_id,
                    retained_stage_root_id=retained_stage_root_id,
                    duplicate_observation_ordinal=observed_stage_ordinal,
                )
                continue
            stage_fingerprint = digest(stage_root)
            stage_root_id, _stage_operators = add_plan(
                graph,
                stage_root,
                kind="regional_operator",
                scope=(
                    f"regional-stage:{execution_id}:"
                    f"{stage_fingerprint}:{retained_stage_ordinal}"
                ),
                evidence_artifact_id=evidence_artifact_id,
            )
            annotate_regional_plan_root(
                graph,
                stage_root_id,
                region=region,
                role=stage_role,
                stage_ordinal=retained_stage_ordinal,
                nesting_level=stage.get("nesting_level"),
                duration_ms=stage.get("duration_ms"),
                intermediate_data_size=subplan.get("Intermediate Data Size"),
                result_destination=subplan.get("Result destination"),
                global_pid=global_pid,
                canonical_stage_identity=identity,
                parent_custom_scan_path=(
                    stage.get("parent_custom_scan_path")
                    or stage.get("parent_plan_path")
                    or ["distributed_subplan", retained_stage_ordinal]
                ),
            )
            graph.add_edge(
                execution_id,
                stage_root_id,
                "citus_internal_stage_plan",
                {
                    "stage_ordinal": retained_stage_ordinal,
                    "nesting_level": stage.get("nesting_level"),
                    "duration_ms": stage.get("duration_ms"),
                    "canonical_stage_id": canonical_stage_id,
                },
            )
            internal_stage_roots[execution_id].append(stage_root_id)
            seen_stage_ids[canonical_stage_id] = stage_root_id
            retained_stage_ordinal += 1
        regional_entries.append(
            {
                "execution_id": execution_id,
                "region": region,
                "source_sql_hash": source_hash,
                "fdw_cursor_number": record.get("fdw_cursor_number"),
                "backend_lineage_id": record.get("backend_lineage_id"),
                "backend_statement_sequence": record.get("backend_statement_sequence"),
                "coordinator_pid": first_text(record, ("coordinator_pid", "pid")),
            }
        )

        task_owner_ids_by_session[session_key].extend(
            operator_ids[path]
            for path in distributed_task_owner_paths(root)
            if path in operator_ids
        )

        for ordinal, task, owner_path in task_instances(root):
            owner_id = operator_ids.get(owner_path, root_id)
            task_sql = first_text(task, TASK_SQL_KEYS)
            query_hash = sql_hash(task_sql)
            source_text_sha256 = correlation_sql_hash(task_sql) if task_sql else ""
            relations = physical_relations(task_sql)
            identity = task_identity(task, query_hash, ordinal)
            if identity in task_identities[(execution_id, global_pid)]:
                graph.issue(
                    "duplicate_citus_task_identity",
                    region=region,
                    global_pid=global_pid,
                    task_identity=identity,
                )
            task_identities[(execution_id, global_pid)].add(identity)
            tuple_data_received = first_text(
                task,
                ("Tuple data received from node", "tuple_data_received"),
            )
            payload_measurement = task_payload_measurement(tuple_data_received)
            task_id = graph.add_node(
                "citus_task",
                f"task:{execution_id}:{identity}",
                {
                    "region": region,
                    "global_pid": global_pid,
                    "regional_execution_id": execution_id,
                    "regional_backend_statement_sequence": record.get(
                        "backend_statement_sequence"
                    ),
                    "task_id": first_text(task, TASK_ID_KEYS),
                    "shard_id": first_text(task, SHARD_ID_KEYS),
                    "attempt": first_text(
                        task,
                        ("Attempt", "attempt", "Attempt Number", "attempt_number"),
                    ),
                    "placement_id": first_text(
                        task,
                        ("Placement ID", "placement_id", "PlacementId", "placementId"),
                    ),
                    "worker": first_text(task, WORKER_KEYS),
                    "worker_endpoint": worker_endpoint(first_text(task, WORKER_KEYS)),
                    "execution_site": (
                        "regional_coordinator"
                        if coordinator_local_worker(
                            first_text(task, WORKER_KEYS),
                            coordinator_endpoint,
                        )
                        else "worker"
                    ),
                    "query_text": task_sql,
                    "normalized_query_hash": query_hash,
                    "source_text_sha256": source_text_sha256 or None,
                    "physical_relations": relations,
                    "inferred_shard_ids": inferred_shard_ids(relations),
                    "tuple_data_received": tuple_data_received,
                    "result_payload_bytes": payload_measurement,
                    "parent_plan_path": list(owner_path),
                    "started_at": task.get("started_at") or task.get("Start Time"),
                    "finished_at": task.get("finished_at") or task.get("End Time"),
                    "evidence_artifact_id": evidence_artifact_id,
                },
            )
            graph.add_edge(
                owner_id,
                task_id,
                "citus_task",
                {
                    "data_flow": {
                        "direction": "target_to_source",
                        "boundary": (
                            "regional_coordinator_local"
                            if coordinator_local_worker(
                                first_text(task, WORKER_KEYS),
                                coordinator_endpoint,
                            )
                            else "worker_to_regional_coordinator"
                        ),
                        "rows": unavailable_row_measurement(
                            "citus_task_result_row_count_not_reported"
                        ),
                        "bytes": payload_measurement,
                    }
                },
            )
            if coordinator_local_worker(
                first_text(task, WORKER_KEYS), coordinator_endpoint
            ):
                graph.add_edge(execution_id, task_id, "coordinator_local_execution")
            tasks_by_session[session_key].append(
                {
                    "node_id": task_id,
                    "execution_id": execution_id,
                    "owner_node_id": owner_id,
                    "task_id": first_text(task, TASK_ID_KEYS),
                    "shard_id": first_text(task, SHARD_ID_KEYS),
                    "query_hash": query_hash,
                    "source_text_sha256": source_text_sha256,
                    "worker_endpoint": worker_endpoint(first_text(task, WORKER_KEYS)),
                    "inferred_shard_ids": inferred_shard_ids(relations),
                    "physical_relations": relations,
                }
            )

    dispatches = add_dispatch_nodes(
        graph,
        gac_operators,
        gac_artifact_id=gac_artifact_id,
        logical_regions=logical_regions,
        network_measurements_by_branch=network_measurements_by_branch,
        branch_regions=fdw_branch_regions(
            bundle.get("gac_network_observation") or {},
            ((bundle.get("execution_context") or {}).get("topology") or {}).get("nodes") or [],
        ),
    )
    match_dispatches(graph, trace_id, dispatches, regional_entries)

    worker_match_entries: list[dict[str, Any]] = []
    for ordinal, record in enumerate(sorted(worker_records, key=canonical_json)):
        evidence_artifact_id = str(record.get(ARTIFACT_ID_KEY) or "") or None
        region = normalize_region(required_text(record, "region", aliases=("fdw_region",)))
        global_pid = required_text(record, "global_pid")
        worker_pid = required_text(record, "worker_pid")
        query_id = required_text(record, "query_id")
        query_text = first_text(record, ("query_text", "query"))
        source_text_sha256 = first_text(record, ("source_text_sha256",))
        correlation_text_sha256 = first_text(
            record, ("correlation_text_sha256", "source_text_sha256")
        )
        if not query_text and not correlation_text_sha256:
            raise TraceContractError(
                "worker plan requires query_text or a correlation SQL fingerprint"
            )
        host = first_text(record, ("worker_host", "worker"))
        endpoint = worker_endpoint(first_text(record, ("worker_endpoint", "worker_address")))
        root = plan_root(record.get("plan"))
        if root is None:
            raise TraceContractError(
                f"worker plan for region={region!r}, global_pid={global_pid!r} has no Plan"
            )
        normalized_query_hash = sql_hash(query_text) if query_text else ""
        identity_hash = normalized_query_hash or correlation_text_sha256
        worker_relations = physical_relations(query_text) or plan_physical_relations(root)
        intermediate_result_refs = citus_intermediate_result_refs(query_text)
        evidence_role = (
            "task_execution"
            if record.get("capture_role") == "task_plan"
            else worker_evidence_role(query_text)
        )
        # Only broadcast reads are projected here; repartition producer and
        # fetch observations stay in citus_intermediate_lifecycle.
        broadcast_read = record.get("result_observation")
        broadcast_read_attributes = (
            {"result_observation": broadcast_read}
            if isinstance(broadcast_read, Mapping)
            and broadcast_read.get("kind") == CITUS_BROADCAST_READ_OBSERVATION_KIND
            else {}
        )
        merge_identity = merge_task_identity(root)
        if merge_identity is not None:
            broadcast_read_attributes["citus_repartition_merge_identity"] = merge_identity
        worker_execution_id = graph.add_node(
            "worker_execution",
            f"worker:{region}:{global_pid}:{worker_pid}:{query_id}:{identity_hash}:{ordinal}",
            {
                **broadcast_read_attributes,
                "schema_version": record.get("schema_version"),
                "source": record.get("source"),
                "settings_snapshot_id": record.get("settings_snapshot_id"),
                "effective_settings": record.get("effective_settings") or {},
                "executor_timing": record.get("executor_timing"),
                "parent_link_status": record.get("parent_link_status"),
                "backend_started_at_unix": record.get("backend_started_at_unix"),
                "region": region,
                "global_pid": global_pid,
                "worker_pid": worker_pid,
                "query_id": query_id,
                "backend_lineage_id": record.get("backend_lineage_id"),
                "backend_statement_sequence": record.get(
                    "backend_statement_sequence"
                ),
                "parent_backend_statement_sequence": record.get(
                    "parent_backend_statement_sequence"
                ),
                "query_text": query_text,
                "normalized_query_hash": normalized_query_hash or None,
                "source_text_sha256": source_text_sha256 or None,
                "correlation_text_sha256": correlation_text_sha256 or None,
                "evidence_role": evidence_role,
                "physical_relations": worker_relations,
                "citus_intermediate_result_refs": intermediate_result_refs,
                "worker_host": host,
                "worker_endpoint": endpoint,
                "raw_worker_plan_hash": digest(root, length=64),
                "started_at_unix": record.get("started_at_unix"),
                "finished_at_unix": record.get("finished_at_unix"),
                "normalized_started_at_unix": record.get("normalized_started_at_unix"),
                "normalized_finished_at_unix": record.get("normalized_finished_at_unix"),
                "clock_alignment": record.get("clock_alignment"),
                "duration_ms": record.get("duration_ms"),
                "timing_source": first_text(record, ("timing_source",)),
                "activity_interval": record.get("activity_interval"),
                "evidence_artifact_id": evidence_artifact_id,
            },
        )
        actual_root_id, _ = add_plan(
            graph,
            root,
            kind="worker_operator",
            scope=f"{worker_execution_id}:actual",
            evidence_artifact_id=evidence_artifact_id,
        )
        graph.add_edge(worker_execution_id, actual_root_id, "actual_worker_plan")

        session_key = (region, global_pid)
        regional_execution_ids = executions_by_session.get(session_key, [])
        if not regional_execution_ids:
            graph.add_edge(trace_id, worker_execution_id, "unclassified_worker_evidence")
            graph.issue(
                "worker_regional_execution_mismatch",
                worker_execution_id=worker_execution_id,
                region=region,
                global_pid=global_pid,
            )
            continue
        all_tasks = tasks_by_session.get(session_key, [])
        candidates = candidate_task_scores(
            all_tasks,
            normalized_query_hash=normalized_query_hash,
            correlation_text_sha256=correlation_text_sha256,
            worker_endpoint_value=endpoint,
            task_id=first_text(record, TASK_ID_KEYS),
            shard_id=first_text(record, SHARD_ID_KEYS),
            inferred_worker_shards=inferred_shard_ids(worker_relations),
        )
        repartition_candidates = [
            execution_id
            for execution_id in regional_execution_ids
            if execution_id in repartition_execution_ids
        ]
        if len(repartition_candidates) == 1 and not candidates:
            regional_execution_id = repartition_candidates[0]
            stage_roots = internal_stage_roots.get(regional_execution_id, [])
            stage_owner_id = (
                stage_roots[0] if len(stage_roots) == 1 else regional_execution_id
            )
            graph.add_edge(
                stage_owner_id,
                worker_execution_id,
                "repartition_stage_worker_execution",
                {
                    "regional_execution_id": regional_execution_id,
                    "stage_binding": (
                        "single_internal_stage"
                        if len(stage_roots) == 1
                        else "regional_fallback"
                    ),
                },
            )
            continue
        if evidence_role == "instrumentation_auxiliary" and not candidates:
            graph.add_edge(
                regional_execution_ids[0] if len(regional_execution_ids) == 1 else trace_id,
                worker_execution_id,
                "auxiliary_worker_evidence",
            )
            continue
        runtime_owner_ids = observed_task_owner_ids(all_tasks, worker_relations)
        if not runtime_owner_ids:
            runtime_owner_ids = sorted(
                set(task_owner_ids_by_session.get(session_key, []))
            )
        worker_match_entries.append(
            {
                "session_key": session_key,
                "regional_execution_ids": regional_execution_ids,
                "worker_execution_id": worker_execution_id,
                "backend_lineage_id": record.get("backend_lineage_id"),
                "backend_statement_sequence": record.get(
                    "backend_statement_sequence"
                ),
                "candidate_scores": candidates,
                "worker_identity_hash": (
                    correlation_text_sha256
                    or source_text_sha256
                    or normalized_query_hash
                ),
                "worker_endpoint": endpoint,
                "endpoint_present": bool(endpoint),
                "same_sql_exists": any(
                    worker_matches_task_hash(
                        task, normalized_query_hash, correlation_text_sha256
                    )
                    for task in all_tasks
                ),
                "evidence_role": evidence_role,
                "nested_execution_parent_id": nested_execution_parent_id(
                    graph,
                    regional_execution_ids,
                    worker_relations,
                ),
                "runtime_task_observation": {
                    "region": region,
                    "global_pid": global_pid,
                    "task_id": first_text(record, TASK_ID_KEYS),
                    "shard_id": first_text(record, SHARD_ID_KEYS),
                    "attempt": first_text(
                        record,
                        ("Attempt", "attempt", "Attempt Number", "attempt_number"),
                    ),
                    "placement_id": first_text(
                        record,
                        ("Placement ID", "placement_id", "PlacementId", "placementId"),
                    ),
                    "worker": host or endpoint,
                    "worker_endpoint": endpoint,
                    "execution_site": "worker",
                    "query_text": query_text,
                    "normalized_query_hash": normalized_query_hash or None,
                    "source_text_sha256": source_text_sha256 or None,
                    "correlation_text_sha256": correlation_text_sha256 or None,
                    "physical_relations": worker_relations,
                    "inferred_shard_ids": inferred_shard_ids(worker_relations),
                    "tuple_data_received": None,
                    "result_payload_bytes": task_payload_measurement(""),
                    "parent_plan_path": [],
                    "started_at": record.get("normalized_started_at_unix"),
                    "finished_at": record.get("normalized_finished_at_unix"),
                    "evidence_artifact_id": evidence_artifact_id,
                    "identity_source": "worker_runtime_observation",
                    "plan_task_record_available": False,
                },
                "runtime_task_owner_ids": runtime_owner_ids,
                "can_materialize_runtime_task": (
                    evidence_role == "task_execution"
                    and bool(endpoint)
                    and len(runtime_owner_ids) == 1
                ),
            }
        )

    instrumentation = bundle.get("instrumentation") or {}
    capture_quality = (
        instrumentation.get("capture_quality")
        if isinstance(instrumentation, Mapping)
        else None
    )
    correlate_worker_entries(graph, trace_id, worker_match_entries, capture_quality)
    local_owners = {}
    for record in record_list(bundle.get("coordinator_task_plans", []), "coordinator_task_plans"):
        region = required_text(record, "region")
        global_pid = required_text(record, "global_pid")
        pid = required_text(record, "coordinator_pid")
        root = plan_root(record.get("plan"))
        if root is None:
            raise TraceContractError("coordinator task requires a local Plan")
        artifact_id = str(record.get(ARTIFACT_ID_KEY) or "") or None
        attributes = {key: value for key, value in record.items()
                      if key not in {"plan", ARTIFACT_ID_KEY}}
        attributes["settings_snapshot_id"] = record.get("settings_snapshot_id")
        attributes["effective_settings"] = record.get("effective_settings") or {}
        attributes.update(execution_site="regional_coordinator", evidence_artifact_id=artifact_id)
        merge_identity = merge_task_identity(root)
        if merge_identity is not None:
            attributes["citus_repartition_merge_identity"] = merge_identity
        task_execution = graph.add_node(
            "coordinator_task_execution",
            canonical_json([region, global_pid, pid, record.get("backend_lineage_id"),
                            record.get("backend_statement_sequence"), digest(root)]),
            attributes,
        )
        task_root, _ = add_plan(
            graph, root, kind="regional_operator", scope=f"{task_execution}:actual",
            evidence_artifact_id=artifact_id,
        )
        graph.add_edge(task_execution, task_root, "coordinator_task_plan")
        graph.nodes[task_root]["attributes"].update(
            region=region, coordinator_pid=pid,
            coordinator_host=record.get("coordinator_host"),
        )
        session_key = (region, global_pid)
        owners = executions_by_session.get(session_key, [])
        if len(owners) > 1 and merge_identity is None:
            if session_key not in local_owners:
                local_owners[session_key] = unique_local_task_owners(
                    graph, owners, tasks_by_session.get(session_key, [])
                )
            fingerprint = first_text(record, ("correlation_text_sha256", "source_text_sha256"))
            owner = local_owners[session_key].get(fingerprint)
            if owner is not None:
                owners = [owner]
        if len(owners) == 1:
            graph.add_edge(owners[0], task_execution, "coordinator_task_execution")
        else:
            graph.add_edge(trace_id, task_execution, "unclassified_coordinator_task_evidence")
            graph.issue("coordinator_task_owner_ambiguous", task_execution_id=task_execution,
                        candidate_execution_ids=owners)
    resolve_unlisted_repartition_tasks(graph, unlisted_jobs_by_execution)
    return finalize(graph, trace_id, trace_token)


def unique_local_task_owners(
    graph: GraphBuilder, executions: list[str], tasks: list[dict[str, Any]]
) -> dict[str, str]:
    """Disambiguate statements on a shared connection using complete task lists."""
    counts = Counter(task["execution_id"] for task in tasks)
    if any(counts[e] != graph.nodes[e]["attributes"]["planned_task_count"] for e in executions):
        return {}
    matches: dict[str, set[str]] = defaultdict(set)
    for task in tasks:
        attrs = graph.nodes[task["node_id"]]["attributes"]
        if attrs["execution_site"] != "regional_coordinator":
            continue
        fingerprint = task["source_text_sha256"]
        if not fingerprint:
            return {}
        matches[fingerprint].add(task["execution_id"])
    return {key: next(iter(ids)) for key, ids in matches.items() if len(ids) == 1}


def resolve_unlisted_repartition_tasks(
    graph: GraphBuilder,
    unlisted_jobs_by_execution: Mapping[str, list[dict[str, Any]]],
) -> None:
    """Bind executed repartition join tasks to their partition identity.

    Only executions already owned by the regional statement are candidates:
    worker plans bound to its repartition stage and its local coordinator task
    plans. See ``repartition_tasks`` for the identity and its validation.
    """
    for execution_id, jobs in sorted(unlisted_jobs_by_execution.items()):
        candidate_ids = sorted(
            str(edge["target"])
            for edge in graph.edges.values()
            if (
                edge["relation"] == "repartition_stage_worker_execution"
                and edge["attributes"].get("regional_execution_id") == execution_id
            )
            or (
                edge["relation"] == "coordinator_task_execution"
                and edge["source"] == execution_id
            )
        )
        candidates = [
            (node_id, graph.nodes[node_id]["attributes"]["citus_repartition_merge_identity"])
            for node_id in candidate_ids
            if "citus_repartition_merge_identity" in graph.nodes[node_id]["attributes"]
        ]
        resolved, issues = resolve_merge_tasks(jobs, candidates) if jobs else ({}, [])
        for node_id, identity in candidates:
            identity["task_identity_status"] = (
                "resolved" if node_id in resolved else "unresolved"
            )
            if node_id in resolved:
                identity["task_key"] = resolved[node_id]
        graph.nodes[execution_id]["attributes"]["resolved_repartition_tasks"] = len(resolved)
        expected_map_tasks = sum(
            sum(int(count) for count in job.get("map_task_counts") or ())
            for job in jobs
        )
        observed_map_tasks = sum(
            1
            for edge in graph.edges.values()
            if edge["relation"] == "repartition_stage_worker_execution"
            and edge["attributes"].get("regional_execution_id") == execution_id
            and "citus_repartition_merge_identity"
            not in graph.nodes[str(edge["target"])]["attributes"]
        )
        if expected_map_tasks:
            graph.nodes[execution_id]["attributes"]["expected_repartition_map_tasks"] = (
                expected_map_tasks
            )
            graph.nodes[execution_id]["attributes"]["observed_repartition_map_tasks"] = (
                observed_map_tasks
            )
            if observed_map_tasks < expected_map_tasks:
                graph.issue(
                    "missing_repartition_map_worker_plans",
                    regional_execution_id=execution_id,
                    expected=expected_map_tasks,
                    observed=observed_map_tasks,
                )
        for issue in issues:
            code = issue.pop("code")
            graph.issue(code, regional_execution_id=execution_id, **issue)


def add_dispatch_nodes(
    graph: GraphBuilder,
    operators: Mapping[tuple[int, ...], str],
    *,
    gac_artifact_id: str | None,
    logical_regions: frozenset[str],
    network_measurements_by_branch: Mapping[str, dict[str, Any]],
    branch_regions: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    dispatches: list[dict[str, Any]] = []
    for path, operator_id in sorted(operators.items()):
        properties = graph.nodes[operator_id]["attributes"]["properties"]
        remote_sql = str(properties.get("Remote SQL") or properties.get("remote_sql") or "")
        if not remote_sql:
            continue
        branch_key = str(properties.get("Citracer Branch ID") or "")
        region = (
            branch_regions[branch_key]
            if branch_regions is not None and branch_key in branch_regions
            else region_from_operator(properties, logical_regions)
        )
        remote_hash = sql_hash(remote_sql)
        branch_id = str(properties.get("Citracer Branch ID") or "").strip()
        cursor_number = positive_int(properties.get("Citracer Cursor Number")) or None
        network_measurement = network_measurements_by_branch.get(branch_id)
        if network_measurement is not None:
            payload_measurement = dict(network_measurement["bytes"])
        else:
            payload_measurement = {
                "availability": "missing",
                "value": None,
                "unit": "bytes",
                "reason_code": "fdw_branch_network_observation_not_available",
                "measurement_kind": "observed",
                "source": "linux_tcp_info_fdw_fetch_callback",
            }
        dispatch_id = graph.add_node(
            "fdw_dispatch",
            f"{operator_id}:{region}:{remote_hash}",
            {
                "region": region,
                "remote_sql": remote_sql,
                "normalized_remote_sql_hash": remote_hash,
                "gac_plan_path": list(path),
                "evidence_artifact_id": gac_artifact_id,
                "fdw_branch_id": branch_id or None,
                "fdw_cursor_number": cursor_number,
                "fdw_invocation_id": branch_id or (
                    "gac-plan-path:" + ".".join(str(index) for index in path)
                ),
                "region_to_gac_payload_bytes": payload_measurement,
                "fdw_fetch_size": (
                    network_measurement.get("fetch_size")
                    if network_measurement is not None
                    else None
                ),
                "fdw_fetch_batch_count": (
                    network_measurement.get("fetch_batch_count")
                    if network_measurement is not None
                    else None
                ),
                "fdw_fetched_rows": (
                    network_measurement.get("fetched_rows")
                    if network_measurement is not None
                    else None
                ),
                "fdw_local_rescan_count": (
                    network_measurement.get("local_rescan_count")
                    if network_measurement is not None
                    else None
                ),
                "fdw_fetch_coverage": (
                    network_measurement.get("coverage")
                    if network_measurement is not None
                    else None
                ),
                "network_observation_ids": (
                    [str(network_measurement["node_id"])]
                    if network_measurement is not None
                    else []
                ),
            },
        )
        graph.add_edge(
            operator_id,
            dispatch_id,
            "fdw_dispatch",
            {
                "data_flow": {
                    "direction": "regional_coordinator_to_gac",
                    "bytes": payload_measurement,
                }
            },
        )
        dispatches.append(
            {
                "node_id": dispatch_id,
                "region": region,
                "sql_hash": remote_hash,
                "fdw_cursor_number": cursor_number,
            }
        )
    return dispatches


def _fdw_socket_key(record: Mapping[str, Any]) -> tuple[Any, ...] | None:
    cookie = record.get("socket_cookie")
    if isinstance(cookie, int) and not isinstance(cookie, bool):
        return ("cookie", cookie)
    local_addr = record.get("local_address")
    remote_addr = record.get("remote_address")
    local_port = record.get("local_port")
    remote_port = record.get("remote_port")
    if local_addr and remote_addr and local_port is not None and remote_port is not None:
        return ("tuple", str(local_addr), int(local_port), str(remote_addr), int(remote_port))
    return None


def add_fdw_network_observation_nodes(
    graph: GraphBuilder,
    trace_id: str,
    trace_token: str,
    bundle: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    observation = bundle.get("gac_network_observation")
    if not isinstance(observation, Mapping) or observation.get("availability") != "observed":
        return {}
    by_branch: dict[str, dict[str, Any]] = {}
    endpoint_bytes_by_socket: dict[tuple[Any, ...], int] = defaultdict(int)
    for endpoint in observation.get("endpoints") or []:
        if not isinstance(endpoint, Mapping):
            continue
        socket_key = _fdw_socket_key(endpoint)
        endpoint_bytes = endpoint.get("bytes_received")
        if socket_key is not None and isinstance(endpoint_bytes, int):
            endpoint_bytes_by_socket[socket_key] += endpoint_bytes
    branch_bytes_by_socket: dict[tuple[Any, ...], int] = defaultdict(int)
    for branch in observation.get("fdw_branches") or []:
        if not isinstance(branch, Mapping):
            continue
        if branch.get("availability") != "observed":
            continue
        socket_key = _fdw_socket_key(branch)
        branch_bytes = branch.get("bytes_received")
        if socket_key is not None and isinstance(branch_bytes, int):
            branch_bytes_by_socket[socket_key] += branch_bytes
    socket_overages: dict[tuple[Any, ...], int] = {}
    for socket_key, branch_total in branch_bytes_by_socket.items():
        if socket_key in endpoint_bytes_by_socket:
            endpoint_total = endpoint_bytes_by_socket[socket_key]
            if branch_total > endpoint_total:
                socket_overages[socket_key] = branch_total - endpoint_total
    socket_overage_bytes = sum(socket_overages.values())
    raw_reconciliation = dict(observation.get("reconciliation") or {})
    if socket_overage_bytes:
        graph.issue(
            "fdw_socket_branch_overage",
            socket_overage_count=len(socket_overages),
            socket_overage_bytes_received=socket_overage_bytes,
        )
    graph.nodes[trace_id]["attributes"]["fdw_network_reconciliation"] = {
        "query_socket_total_bytes_received": observation.get("total_bytes_received"),
        **raw_reconciliation,
        "socket_overage_count": max(
            int(raw_reconciliation.get("socket_overage_count") or 0),
            len(socket_overages),
        ),
        "socket_overage_bytes_received": max(
            int(raw_reconciliation.get("socket_overage_bytes_received") or 0),
            socket_overage_bytes,
        ),
        "byte_semantics": observation.get("byte_semantics"),
    }
    for branch in observation.get("fdw_branches") or []:
        if not isinstance(branch, Mapping):
            continue
        branch_id = str(branch.get("branch_id") or "").strip()
        bytes_received = branch.get("bytes_received")
        if not branch_id or not isinstance(bytes_received, int):
            continue
        socket_key = _fdw_socket_key(branch)
        branch_overage = socket_overages.get(socket_key, 0) if socket_key is not None else 0
        branch_coverage = (
            dict(branch.get("coverage"))
            if isinstance(branch.get("coverage"), Mapping)
            else branch.get("coverage")
        )
        if branch_overage > 0:
            if not isinstance(branch_coverage, dict):
                branch_coverage = {}
            branch_coverage["status"] = "partial"
            branch_coverage["reason_code"] = "fdw_socket_branch_overage"
            branch_coverage["socket_overage_bytes_received"] = branch_overage
        identity = {
            "trace_token": trace_token,
            "branch_id": branch_id,
        }
        node_id = graph.add_node(
            "fdw_network_observation",
            f"fdw-network:{digest(identity)}",
            {
                "fdw_branch_id": branch_id,
                "server_oid": branch.get("server_oid"),
                "fdw_cursor_number": branch.get("cursor_number"),
                "direction": "regional_coordinator_to_gac",
                "async_capable": bool(branch.get("async_capable")),
                "fetch_size": branch.get("fetch_size"),
                "fetch_batch_count": branch.get("fetch_batch_count"),
                "fetched_rows": branch.get("fetched_rows"),
                "rescan_count": branch.get("rescan_count"),
                "local_rescan_count": branch.get("local_rescan_count"),
                "async_handoff_count": branch.get("async_handoff_count"),
                "local_address": branch.get("local_address"),
                "local_port": branch.get("local_port"),
                "remote_address": branch.get("remote_address"),
                "remote_port": branch.get("remote_port"),
                "socket_cookie": branch.get("socket_cookie"),
                "coverage": branch_coverage,
                "bytes_received": {
                    "availability": branch.get("availability", "missing"),
                    "value": (
                        bytes_received
                        if branch.get("availability") == "observed"
                        else None
                    ),
                    "unit": "bytes",
                    "boundary": "regional_coordinator_to_gac_via_postgres_fdw",
                    "measurement_kind": "observed",
                    "source": "linux_tcp_info_fdw_fetch_callback",
                    "byte_semantics": observation.get("byte_semantics"),
                    "aggregation_scope": "postgres_fdw_branch_fetch_batches",
                    "reason_code": (
                        "fdw_socket_branch_overage"
                        if branch_overage > 0
                        else branch.get("reason_code")
                    ),
                    **(
                        {"coverage_status": "partial"}
                        if branch_overage > 0
                        else {}
                    ),
                },
            },
        )
        graph.add_edge(trace_id, node_id, "network_observation")
        by_branch[branch_id] = {
            "node_id": node_id,
            "bytes": graph.nodes[node_id]["attributes"]["bytes_received"],
            "cursor_number": branch.get("cursor_number"),
            "fetch_size": branch.get("fetch_size"),
            "fetch_batch_count": branch.get("fetch_batch_count"),
            "fetched_rows": branch.get("fetched_rows"),
            "local_rescan_count": branch.get("local_rescan_count"),
            "coverage": branch_coverage,
        }
    return by_branch

def task_payload_measurement(value: str) -> dict[str, Any]:
    parsed = parse_byte_size(value)
    if parsed is None:
        return {
            "availability": "missing",
            "value": None,
            "unit": "bytes",
            "reason_code": "citus_task_payload_not_reported",
            "measurement_kind": "observed",
            "source": "citus_explain_tuple_data_received",
        }
    return {
        "availability": "observed",
        "value": parsed,
        "unit": "bytes",
        "display_value": value,
        "boundary": "worker_to_regional_coordinator",
        "measurement_kind": "observed",
        "source": "citus_explain_tuple_data_received",
        "interpretation": (
            "libpq result-field payload accumulated by Citus; excludes protocol, "
            "TCP, TLS, and lower network-layer overhead"
        ),
    }


def match_dispatches(
    graph: GraphBuilder,
    trace_id: str,
    dispatches: list[Mapping[str, Any]],
    regional_entries: list[Mapping[str, Any]],
) -> None:
    dispatch_by_id = {str(item["node_id"]): item for item in dispatches}
    entry_by_id = {str(item["execution_id"]): item for item in regional_entries}
    matched_dispatches: set[str] = set()
    matched_executions: set[str] = set()

    def add_dispatch_edge(
        dispatch_id: str,
        execution_id: str,
        *,
        cursor_matched: bool,
        invocation_ordinal: int | None = None,
        invocation_count: int | None = None,
    ) -> None:
        dispatch_node = graph.nodes[dispatch_id]
        data_flow: dict[str, Any] = {
            "direction": "target_to_source",
            "boundary": "regional_coordinator_to_gac",
            "rows": unavailable_row_measurement(
                "postgres_fdw_result_row_count_not_bound_to_remote_statement"
            ),
            "bytes": dispatch_node["attributes"].get("region_to_gac_payload_bytes"),
        }
        attributes: dict[str, Any] = {
            "correlation_method": (
                "postgres_fdw_cursor_number_and_exact_remote_sql"
                if cursor_matched
                else "region_and_exact_remote_sql"
            ),
            "data_flow": data_flow,
        }
        if invocation_count is not None and invocation_count > 1:
            attributes["rescan_invocation"] = True
            attributes["invocation_ordinal"] = invocation_ordinal
            attributes["invocation_count"] = invocation_count
            data_flow["bytes_scope"] = "fdw_branch_total_across_rescans"
        graph.add_edge(dispatch_id, execution_id, "dispatches_to", attributes)
        matched_dispatches.add(dispatch_id)
        matched_executions.add(execution_id)

    # Stage A: A postgres_fdw ForeignScanState allocates one unique cursor
    # number per remote backend session and reuses it across parameterized
    # rescans. Bind all single-session executions of a uniquely cursor-owned
    # (region, remote_sql_hash, cursor_number) before falling back to strict
    # 1-to-1 bipartite matching for dispatches without direct cursor identity.
    cursor_dispatch_groups: dict[tuple[str, str, int], list[Mapping[str, Any]]] = defaultdict(list)
    uncoursored_dispatch_keys: set[tuple[str, str]] = set()
    for dispatch in dispatches:
        key_base = (str(dispatch["region"]), str(dispatch["sql_hash"]))
        dispatch_cursor = positive_int(dispatch.get("fdw_cursor_number"))
        if dispatch_cursor:
            cursor_dispatch_groups[(*key_base, dispatch_cursor)].append(dispatch)
        else:
            uncoursored_dispatch_keys.add(key_base)

    cursor_entry_groups: dict[tuple[str, str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for entry in regional_entries:
        entry_cursor = positive_int(entry.get("fdw_cursor_number"))
        if entry_cursor:
            cursor_entry_groups[
                (str(entry["region"]), str(entry["source_sql_hash"]), entry_cursor)
            ].append(entry)

    for (region, sql_hash_value, cursor_number), group in sorted(
        cursor_dispatch_groups.items()
    ):
        if len(group) != 1 or (region, sql_hash_value) in uncoursored_dispatch_keys:
            continue
        candidates = cursor_entry_groups.get((region, sql_hash_value, cursor_number), [])
        if not candidates:
            continue
        if len(candidates) > 1:
            lineages = {
                str(
                    item.get("backend_lineage_id")
                    or item.get("coordinator_pid")
                    or ""
                )
                for item in candidates
            }
            if len(lineages) != 1 or not next(iter(lineages)):
                continue
        ordered = sorted(
            candidates,
            key=lambda item: (
                str(item.get("backend_lineage_id") or ""),
                int(item.get("backend_statement_sequence") or 0),
                str(item["execution_id"]),
            ),
        )
        dispatch_id = str(group[0]["node_id"])
        total = len(ordered)
        for ordinal, entry in enumerate(ordered, start=1):
            add_dispatch_edge(
                dispatch_id,
                str(entry["execution_id"]),
                cursor_matched=True,
                invocation_ordinal=ordinal if total > 1 else None,
                invocation_count=total if total > 1 else None,
            )

    # Stage B: Strict 1-to-1 matching for any remaining dispatches/executions.
    remaining_dispatches = [
        item for item in dispatches if str(item["node_id"]) not in matched_dispatches
    ]
    remaining_entries = [
        item for item in regional_entries if str(item["execution_id"]) not in matched_executions
    ]
    candidate_scores: dict[str, dict[str, int]] = {}
    for entry in remaining_entries:
        scores: dict[str, int] = {}
        for dispatch in remaining_dispatches:
            if entry["region"] != dispatch["region"]:
                continue
            if entry["source_sql_hash"] != dispatch["sql_hash"]:
                continue
            entry_cursor = positive_int(entry.get("fdw_cursor_number"))
            dispatch_cursor = positive_int(dispatch.get("fdw_cursor_number"))
            if entry_cursor and dispatch_cursor and entry_cursor != dispatch_cursor:
                continue
            scores[str(dispatch["node_id"])] = 1100 if entry_cursor and dispatch_cursor else 100
        candidate_scores[str(entry["execution_id"])] = scores

    resolution = resolve_bipartite(candidate_scores)
    for match in resolution.matches:
        dispatch = dispatch_by_id[match.left_id]
        entry = entry_by_id[match.right_id]
        cursor_matched = (
            positive_int(dispatch.get("fdw_cursor_number")) is not None
            and positive_int(dispatch.get("fdw_cursor_number"))
            == positive_int(entry.get("fdw_cursor_number"))
        )
        add_dispatch_edge(
            match.left_id,
            match.right_id,
            cursor_matched=cursor_matched,
        )

    for dispatch in dispatches:
        dispatch_id = str(dispatch["node_id"])
        if dispatch_id in matched_dispatches:
            continue
        candidates = sorted(
            execution_id
            for execution_id, scores in candidate_scores.items()
            if dispatch_id in scores
        )
        reason = "region_not_identified" if not dispatch["region"] else (
            "regional_execution_not_found"
            if not candidates
            else "regional_execution_not_unique"
        )
        graph.add_edge(trace_id, dispatch_id, "ambiguous_dispatch", {"reason": reason})
        graph.issue(reason, dispatch_id=dispatch_id, candidate_execution_ids=candidates)

    for entry in regional_entries:
        execution_id = str(entry["execution_id"])
        if execution_id not in matched_executions:
            graph.issue(
                "fdw_dispatch_not_identified_for_regional_execution",
                regional_execution_id=execution_id,
                candidate_dispatch_ids=sorted(candidate_scores.get(execution_id, {})),
            )


def finalize(graph: GraphBuilder, trace_id: str, trace_token: str) -> dict[str, Any]:
    kinds = Counter(node["kind"] for node in graph.nodes.values())
    relations = Counter(edge["relation"] for edge in graph.edges.values())
    gac_uses_fdw = any(
        node["kind"] == "gac_operator"
        and str(node.get("attributes", {}).get("properties", {}).get("Node Type"))
        == "Foreign Scan"
        for node in graph.nodes.values()
    )
    task_ids = {node["id"] for node in graph.nodes.values() if node["kind"] == "citus_task"}
    coordinator_local_task_ids = {
        edge["target"]
        for edge in graph.edges.values()
        if edge["relation"] == "coordinator_local_execution"
    }
    worker_task_ids = task_ids - coordinator_local_task_ids
    planned_task_total = sum(
        positive_int(node["attributes"].get("planned_task_count"))
        for node in graph.nodes.values()
        if node["kind"] == "regional_execution"
    )
    resolved_by_kind = Counter(
        node["kind"]
        for node in graph.nodes.values()
        if (node["attributes"].get("citus_repartition_merge_identity") or {}).get(
            "task_identity_status"
        ) == "resolved"
    )
    resolved_worker_tasks = resolved_by_kind["worker_execution"]
    resolved_coordinator_tasks = resolved_by_kind["coordinator_task_execution"]
    coordinator_local_task_count = len(coordinator_local_task_ids) + resolved_coordinator_tasks
    planned_worker_task_total = max(
        planned_task_total - coordinator_local_task_count, 0
    )
    matches = Counter(
        edge["source"]
        for edge in graph.edges.values()
        if edge["relation"] == "actual_worker_execution" and edge["source"] in worker_task_ids
    )
    exact_matched = sum(count == 1 for count in matches.values())
    # Resolved repartition plans are already counted as stage worker plans.
    matched = exact_matched + resolved_worker_tasks
    group_scoped = relations["group_scoped_worker_execution"]
    duplicate = sum(count > 1 for count in matches.values())
    expected_worker_tasks = planned_worker_task_total or len(worker_task_ids)
    missing = max(
        expected_worker_tasks - len(matches) - resolved_worker_tasks - group_scoped, 0
    )
    unlisted_repartition = sum(
        node["attributes"].get("unlisted_repartition_tasks", 0)
        for node in graph.nodes.values() if node["kind"] == "regional_execution"
    )
    resolved_repartition = resolved_worker_tasks + resolved_coordinator_tasks
    unresolved_repartition = max(unlisted_repartition - resolved_repartition, 0)
    missing_repartition_map_tasks = sum(
        max(
            positive_int(node["attributes"].get("expected_repartition_map_tasks"))
            - positive_int(node["attributes"].get("observed_repartition_map_tasks")),
            0,
        )
        for node in graph.nodes.values()
        if node["kind"] == "regional_execution"
        and "expected_repartition_map_tasks" in node["attributes"]
    )
    task_visibility: dict[str, Any] = {}
    if unlisted_repartition:
        task_visibility["unlisted_repartition_tasks"] = unlisted_repartition
    if resolved_repartition:
        task_visibility.update(
            resolved_repartition_tasks=resolved_repartition,
            resolved_repartition_worker_tasks=resolved_worker_tasks,
            repartition_task_identity_source="citus_repartition_result_ids",
        )
    if missing_repartition_map_tasks:
        task_visibility["missing_repartition_map_tasks"] = missing_repartition_map_tasks
    if unresolved_repartition:
        task_visibility.update(
            reason_code="citus_repartition_task_list_not_exposed",
            unresolved_repartition_tasks=unresolved_repartition,
        )
    expects_remote_execution = bool(
        gac_uses_fdw or kinds["fdw_dispatch"] or kinds["regional_execution"]
    )
    expects_worker_execution = bool(
        task_ids
        or planned_task_total
        or coordinator_local_task_ids
        or relations["repartition_stage_worker_execution"]
        or relations["nested_worker_execution"]
    )
    if duplicate:
        graph.issue("duplicate_worker_evidence_for_task", task_count=duplicate)
    matched_fdw_dispatches = len(
        {
            edge["source"]
            for edge in graph.edges.values()
            if edge["relation"] == "dispatches_to"
        }
    )
    matched_regional_executions = len(
        {
            edge["target"]
            for edge in graph.edges.values()
            if edge["relation"] == "dispatches_to"
        }
    )
    coverage_report = {
        "gac_plan": coverage(int(kinds["gac_operator"] > 0), operators=kinds["gac_operator"]),
        "fdw_dispatch": coverage(
            kinds["fdw_dispatch"],
            applicable=expects_remote_execution,
            matched=matched_fdw_dispatches,
            matched_regional_executions=relations["dispatches_to"],
            ambiguous=relations["ambiguous_dispatch"],
            complete=(
                kinds["fdw_dispatch"] > 0
                and matched_fdw_dispatches == kinds["fdw_dispatch"]
                and relations["ambiguous_dispatch"] == 0
                and matched_regional_executions == kinds["regional_execution"]
            ),
        ),
        "regional_plan": coverage(
            relations["regional_plan"],
            applicable=expects_remote_execution,
            executions=kinds["regional_execution"],
            operators=kinds["regional_operator"],
        ),
        "citus_tasks": coverage(
            kinds["citus_task"],
            planned=planned_task_total,
            **task_visibility,
            complete=(
                planned_task_total == 0
                or kinds["citus_task"] + resolved_repartition == planned_task_total
            ),
        ),
        "actual_worker_plans": coverage(
            (
                exact_matched
                + group_scoped
                + relations["repartition_stage_worker_execution"]
                + relations["nested_worker_execution"]
            ),
            applicable=expects_worker_execution,
            expected_tasks=expected_worker_tasks,
            coordinator_local_tasks=coordinator_local_task_count,
            repartition_stage_worker_plans=relations[
                "repartition_stage_worker_execution"
            ],
            matched_tasks=matched,
            group_scoped_worker_plans=group_scoped,
            attribution_status=(
                "partial_task_identity" if unresolved_repartition else
                "bounded" if group_scoped else
                "repartition_partition_identity" if resolved_repartition else "exact"
            ),
            **task_visibility,
            missing_tasks=missing,
            duplicate_task_matches=duplicate,
            auxiliary=relations["auxiliary_worker_evidence"],
            nested_worker_executions=relations["nested_worker_execution"],
            ambiguous=(
                relations["ambiguous_worker_evidence"]
                + relations["unclassified_worker_evidence"]
                + relations["unmatched_worker_evidence"]
            ),
            complete=(
                (
                    bool(worker_task_ids)
                    or bool(coordinator_local_task_ids)
                    or bool(relations["repartition_stage_worker_execution"])
                    or bool(group_scoped)
                )
                and matched + group_scoped == expected_worker_tasks
                and not unresolved_repartition
                and missing_repartition_map_tasks == 0
                and duplicate == 0
                and relations["ambiguous_worker_evidence"] == 0
                and relations["unclassified_worker_evidence"] == 0
                and relations["unmatched_worker_evidence"] == 0
            ),
        ),
    }
    return graph.build(
        schema_version=LOGICAL_SCHEMA_VERSION,
        trace_token=trace_token,
        root_node_id=trace_id,
        coverage=coverage_report,
    )


def citus_internal_stage_role(root: Mapping[str, Any]) -> str:
    distributed = root.get("Distributed Query")
    job = distributed.get("Job") if isinstance(distributed, Mapping) else None
    dependent = job.get("Dependent Jobs") if isinstance(job, Mapping) else None
    if isinstance(dependent, list) and any(
        isinstance(item, Mapping)
        and ("Map Task Count" in item or "Merge Task Count" in item)
        for item in dependent
    ):
        return "repartition_materialization"
    # Aggregate/Sort wrappers do not hide the local Citus job. Remote Plan
    # copies and separately executed Subplans are not local plan children.
    children = root.get("Plans")
    if isinstance(children, list) and any(
        isinstance(child, Mapping)
        and citus_internal_stage_role(child) == "repartition_materialization"
        for child in children
    ):
        return "repartition_materialization"
    return "internal_materialization"


def annotate_regional_plan_root(
    graph: GraphBuilder,
    node_id: str,
    *,
    region: str,
    role: str,
    stage_ordinal: int | None = None,
    nesting_level: Any = None,
    duration_ms: Any = None,
    intermediate_data_size: Any = None,
    result_destination: Any = None,
    global_pid: Any = None,
    canonical_stage_identity: Mapping[str, Any] | None = None,
    parent_custom_scan_path: Any = None,
) -> None:
    """Attach display-neutral Citus stage semantics to an observed plan root."""
    attributes = graph.nodes[node_id]["attributes"]
    attributes["region"] = region
    attributes["citus_stage_role"] = role
    if stage_ordinal is not None:
        attributes["citus_stage_ordinal"] = stage_ordinal
    if global_pid not in (None, ""):
        attributes["global_pid"] = str(global_pid)
    if canonical_stage_identity:
        attributes["canonical_stage_id"] = canonical_stage_identity.get("stage_id")
        attributes["stage_identity_method"] = canonical_stage_identity.get(
            "identity_method"
        )
        attributes["stage_identity_components"] = canonical_stage_identity.get(
            "components"
        )
        attributes["stage_observation_count"] = 1
    if parent_custom_scan_path not in (None, ""):
        attributes["parent_custom_scan_path"] = list(parent_custom_scan_path)
    for key, value in (
        ("citus_nesting_level", nesting_level),
        ("stage_duration_ms", duration_ms),
        ("intermediate_data_size", intermediate_data_size),
        ("result_destination", result_destination),
    ):
        if value is not None and value != "":
            attributes[key] = value


def coordinator_local_worker(value: str, coordinator_endpoint: str = "") -> bool:
    endpoint = worker_endpoint(value)
    if not endpoint:
        return False
    host = endpoint.rsplit(":", 1)[0].strip("[]").lower()
    coordinator_host = worker_endpoint(coordinator_endpoint).lower()
    return host in {"localhost", "127.0.0.1", "::1"} or (
        bool(coordinator_host) and host == coordinator_host
    )


def coverage(observed: int, **details: Any) -> dict[str, Any]:
    applicable = bool(details.pop("applicable", True))
    explicit = details.pop("complete", None)
    ambiguous = int(details.get("ambiguous", 0))
    if not applicable:
        status = "not_applicable"
    elif explicit is not None:
        status = "complete" if explicit else ("unavailable" if observed == 0 else "partial")
    else:
        status = "unavailable" if observed == 0 else ("partial" if ambiguous else "complete")
    return {"status": status, "observed": observed, **dict(sorted(details.items()))}


def logical_regions_from_capture(
    bundle: Mapping[str, Any], regional_records: list[dict[str, Any]]
) -> frozenset[str]:
    """Return region identities declared by this capture, never a product-wide list."""
    regions = {
        normalize_region(first_text(record, REGION_KEYS))
        for record in regional_records
    }
    execution_context = bundle.get("execution_context")
    if isinstance(execution_context, Mapping):
        topology = execution_context.get("topology")
        if isinstance(topology, Mapping):
            declared = topology.get("logical_regions")
            if isinstance(declared, list):
                regions.update(normalize_region(str(value)) for value in declared)
            nodes = topology.get("nodes")
            if isinstance(nodes, list):
                for node in nodes:
                    if not isinstance(node, Mapping):
                        continue
                    role = normalize_region(str(node.get("node_role") or ""))
                    if role in {"gac", "global", "analytics"}:
                        continue
                    regions.add(
                        normalize_region(str(node.get("logical_region") or ""))
                    )
    return frozenset(region for region in regions if region and region != "global")


def region_from_operator(
    operator: Mapping[str, Any], logical_regions: frozenset[str]
) -> str:
    explicit = first_text(operator, REGION_KEYS)
    if explicit:
        normalized = normalize_region(explicit)
        return normalized if normalized in logical_regions else ""
    candidates = " ".join(
        str(operator.get(key) or "")
        for key in (
            "Relations",
            "Schema",
            "Server Name",
            "Foreign Server",
            "Relation Name",
        )
    ).lower()
    matches = {
        region
        for region in logical_regions
        if re.search(
            rf"(?<![a-z0-9]){re.escape(region)}(?![a-z0-9])",
            candidates,
        )
    }
    return next(iter(matches)) if len(matches) == 1 else ""


def distributed_task_owner_paths(root: Mapping[str, Any]) -> list[tuple[int, ...]]:
    """Return plan paths whose Citus job declares one or more tasks."""
    return sorted({path for path, _ in declared_task_counts(root)})


def positive_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(parsed, 0)


def normalize_region(region: str) -> str:
    return region.strip().lower()


def worker_endpoint(value: str) -> str:
    text = value.strip().lower()
    if not text:
        return ""
    host_match = re.search(r"(?:^|\s)host=([^\s]+)", text)
    if host_match:
        return host_match.group(1).strip("[]")
    if text.startswith("[") and "]" in text:
        return text[1 : text.index("]")]
    return text.split(":", 1)[0].split()[0]


def physical_relations(query_text: str) -> list[str]:
    """Return physical shard relations explicitly named in task SQL."""
    relations = {
        f"{schema}.{relation}"
        for schema, relation in re.findall(
            r'(?i)(?:"?([a-z_][\w$]*)"?\s*\.\s*)?"?([a-z_][\w$]*_\d+)"?',
            query_text,
        )
    }
    return sorted(relations)


def plan_physical_relations(root: Mapping[str, Any]) -> list[str]:
    """Recover shard relations when privacy settings omit worker SQL text."""
    relations: set[str] = set()

    def visit(operator: Mapping[str, Any]) -> None:
        relation = str(operator.get("Relation Name") or "").strip('"')
        schema = str(operator.get("Schema") or "").strip('"')
        if relation:
            relations.add(f"{schema}.{relation}" if schema else relation)
        children = operator.get("Plans")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, Mapping):
                    visit(child)

    visit(root)
    return sorted(relations)


def inferred_shard_ids(relations: list[str]) -> list[str]:
    """Extract shard suffixes without treating them as declared task identity."""
    return sorted(
        {
            match.group(1)
            for relation in relations
            if (match := re.search(r"_(\d+)$", relation)) is not None
        }
    )


def observed_task_owner_ids(
    planned_tasks: list[Mapping[str, Any]], observed_relations: list[str]
) -> list[str]:
    """Resolve a sampled Citus branch from worker-plan shard relations."""
    observed_families = {relation_family(value) for value in observed_relations}
    observed_families.discard("")
    if not observed_families:
        return []
    owners = {
        str(task.get("owner_node_id") or "")
        for task in planned_tasks
        if observed_families
        & {
            relation_family(str(value))
            for value in task.get("physical_relations") or []
        }
    }
    owners.discard("")
    return sorted(owners)


def relation_family(value: str) -> str:
    relation = value.strip().strip('"').lower().rsplit(".", 1)[-1]
    return re.sub(r"_\d+$", "", relation)


def citus_intermediate_result_refs(query_text: str) -> list[dict[str, int | str]]:
    """Extract Citus repartition result identities exposed by worker SQL."""
    return [
        {
            "result_set_id": f"repartition_{match.group(1)}",
            "source_partition_id": int(match.group(2)),
            "destination_partition_id": int(match.group(3)),
        }
        for match in re.finditer(
            r"\brepartition_(\d+)_(\d+)_(\d+)\b", query_text, flags=re.I
        )
    ]


def worker_matches(task_endpoint: Any, evidence_endpoint: Any) -> bool:
    task = worker_endpoint(str(task_endpoint or ""))
    evidence = worker_endpoint(str(evidence_endpoint or ""))
    return bool(task and evidence and task == evidence)


def worker_matches_task_hash(
    task: Mapping[str, Any], normalized_hash: str, source_text_sha256: str
) -> bool:
    if source_text_sha256 and task.get("source_text_sha256") == source_text_sha256:
        return True
    return bool(normalized_hash and task.get("query_hash") == normalized_hash)


def candidate_task_scores(
    tasks: list[Mapping[str, Any]],
    *,
    normalized_query_hash: str,
    correlation_text_sha256: str,
    worker_endpoint_value: str,
    task_id: str,
    shard_id: str,
    inferred_worker_shards: list[str],
) -> dict[str, int]:
    """Build identity candidates without using temporal proximity."""
    scores: dict[str, int] = {}
    for task in tasks:
        if not worker_matches_task_hash(
            task, normalized_query_hash, correlation_text_sha256
        ):
            continue
        task_endpoint = str(task.get("worker_endpoint") or "")
        if worker_endpoint_value and task_endpoint and not worker_matches(
            task_endpoint, worker_endpoint_value
        ):
            continue
        expected_task_id = str(task.get("task_id") or "")
        if task_id and expected_task_id and task_id != expected_task_id:
            continue
        expected_shards = {
            str(task.get("shard_id") or ""),
            *(str(value) for value in task.get("inferred_shard_ids") or []),
        } - {""}
        observed_shards = {shard_id, *inferred_worker_shards} - {""}
        if observed_shards and expected_shards and observed_shards.isdisjoint(expected_shards):
            continue

        score = 1
        if correlation_text_sha256 and task.get("source_text_sha256") == correlation_text_sha256:
            score += 16
        elif normalized_query_hash and task.get("query_hash") == normalized_query_hash:
            score += 8
        if worker_endpoint_value and task_endpoint:
            score += 8
        if task_id and expected_task_id:
            score += 32
        if observed_shards and expected_shards:
            score += 24
        scores[str(task["node_id"])] = score
    return scores


def correlate_worker_entries(
    graph: GraphBuilder,
    trace_id: str,
    entries: list[Mapping[str, Any]],
    capture_quality: Mapping[str, Any] | None = None,
) -> None:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        grouped[tuple(entry["session_key"])].append(dict(entry))

    for execution_entries in grouped.values():
        if associate_equivalent_execution_group(graph, execution_entries, capture_quality):
            continue
        refine_repeated_task_candidates_by_statement_order(
            graph, execution_entries
        )
        by_worker = {
            str(entry["worker_execution_id"]): dict(entry["candidate_scores"])
            for entry in execution_entries
        }
        resolution = resolve_bipartite(by_worker)
        entry_by_worker = {
            str(entry["worker_execution_id"]): entry for entry in execution_entries
        }
        for match in resolution.matches:
            matched_entry = entry_by_worker[match.right_id]
            refinement = matched_entry.get("candidate_refinement")
            task_attributes = graph.nodes[match.left_id]["attributes"]
            graph.add_edge(
                match.left_id,
                match.right_id,
                "actual_worker_execution",
                {
                    "correlation_method": (
                        refinement["method"]
                        if refinement
                        else "unique_bipartite_identity_matching"
                    ),
                    "identity_score": match.score,
                    "candidate_refinement": refinement,
                    "data_flow": {
                        "direction": "target_to_source",
                        "boundary": "worker_backend_to_citus_task",
                        "rows": unavailable_row_measurement(
                            "worker_plan_root_rows_are_reported_on_plan_edge"
                        ),
                        "bytes": task_attributes.get("result_payload_bytes"),
                    },
                },
            )
        for worker_id, candidate_refs in resolution.ambiguous.items():
            entry = entry_by_worker[worker_id]
            parent = correlation_parent(entry, trace_id)
            graph.add_edge(
                parent,
                worker_id,
                "ambiguous_worker_evidence",
                {
                    "reason": "task_identity_not_unique",
                    "candidate_refs": list(candidate_refs),
                    "correlation_method": "bipartite_identity_matching",
                },
            )
            graph.issue(
                "task_identity_not_unique",
                worker_execution_id=worker_id,
                candidate_task_ids=list(candidate_refs),
            )
        for worker_id in resolution.unmatched:
            entry = entry_by_worker[worker_id]
            if materialize_runtime_task(graph, entry, worker_id):
                continue
            nested_parent_id = str(entry.get("nested_execution_parent_id") or "")
            if (
                nested_parent_id
                and entry.get("endpoint_present")
                and not entry.get("same_sql_exists")
                and entry.get("evidence_role")
                in {"task_execution", "execution_statement"}
            ):
                graph.add_edge(
                    nested_parent_id,
                    worker_id,
                    "nested_worker_execution",
                    {
                        "reason": "query_scoped_nested_execution",
                        "correlation_method": (
                            "regional_global_pid_and_relation_family"
                        ),
                    },
                )
                continue
            if not entry.get("endpoint_present"):
                reason = "worker_endpoint_missing"
            elif entry.get("same_sql_exists"):
                reason = "task_worker_mismatch"
            else:
                reason = "task_sql_not_found"
            parent = correlation_parent(entry, trace_id)
            graph.add_edge(
                parent,
                worker_id,
                "unmatched_worker_evidence",
                {
                    "reason": reason,
                    "candidate_refs": [],
                    "correlation_method": "bipartite_identity_matching",
                },
            )
            graph.issue(reason, worker_execution_id=worker_id, candidate_task_ids=[])


def associate_equivalent_execution_group(
    graph: GraphBuilder,
    entries: list[dict[str, Any]],
    capture_quality: Mapping[str, Any] | None = None,
) -> bool:
    """Bind complete worker evidence to indistinguishable repeated statements.

    Public Citus evidence can prove trace membership while leaving two equivalent
    statement instances indistinguishable. This path accepts only a closed task
    cardinality/multiset invariant and preserves that ambiguity as a typed group.
    """
    if not entries:
        return False
    execution_ids = sorted(
        {
            str(value)
            for entry in entries
            for value in entry.get("regional_execution_ids") or []
            if value
        }
    )
    if len(execution_ids) < 2:
        return False
    executions = [graph.nodes.get(value, {}) for value in execution_ids]
    attributes = [value.get("attributes", {}) for value in executions]
    if any(
        value.get("global_pid_correlation_method") != "direct_citus_backend_gpid"
        for value in attributes
    ):
        return False
    source_sql = {
        normalize_sql(str(value.get("source_remote_sql") or ""))
        for value in attributes
    }
    source_sql.discard("")
    backend_lineages = {
        str(value.get("backend_lineage_id") or "") for value in attributes
    }
    planned_counts = [positive_int(value.get("planned_task_count")) for value in attributes]
    if (
        len(source_sql) != 1
        or len(backend_lineages) != 1
        or "" in backend_lineages
        or any(value <= 0 for value in planned_counts)
        or len(set(planned_counts)) != 1
        or sum(planned_counts) != len(entries)
    ):
        return False

    occurrences = Counter(
        (
            str(entry.get("worker_identity_hash") or ""),
            str(entry.get("worker_endpoint") or ""),
        )
        for entry in entries
    )
    if (
        any(not identity_hash or not endpoint for identity_hash, endpoint in occurrences)
        or len(occurrences) != planned_counts[0]
        or set(occurrences.values()) != {len(execution_ids)}
    ):
        return False

    if refine_serial_equivalent_executions(graph, entries, attributes, capture_quality):
        return False

    region, global_pid = tuple(entries[0]["session_key"])
    group_id = graph.add_node(
        "regional_execution_group",
        f"equivalent-regional-executions:{region}:{global_pid}:{':'.join(execution_ids)}",
        {
            "region": region,
            "global_pid": global_pid,
            "member_execution_ids": execution_ids,
            "member_count": len(execution_ids),
            "worker_execution_count": len(entries),
            "task_identity_count": len(occurrences),
            "tasks_per_member": planned_counts[0],
            "equivalence_basis": "same_remote_sql_backend_lineage_and_task_multiset",
            "attribution_status": "bounded_to_equivalent_execution_group",
        },
    )
    for execution_id in execution_ids:
        graph.add_edge(
            execution_id,
            group_id,
            "equivalent_execution_group_member",
            {"correlation_method": "direct_gpid_and_equivalent_remote_sql"},
        )
    for entry in entries:
        graph.add_edge(
            group_id,
            str(entry["worker_execution_id"]),
            "group_scoped_worker_execution",
            {
                "correlation_method": "direct_gpid_and_closed_task_multiset",
                "candidate_regional_execution_refs": execution_ids,
                "attribution_status": "bounded_to_equivalent_execution_group",
            },
        )
    return True


def executor_runs(attributes: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """Require consecutive completed Runs followed by exactly one Finish."""
    timing = attributes.get("executor_timing")
    if not isinstance(timing, Mapping):
        return None
    if (
        timing.get("source") != "postgres_executor_segments"
        or timing.get("scope") != "executor_run_and_finish"
        or timing.get("clock") != "clock_monotonic"
        or timing.get("complete") is not True
        or type(timing.get("dropped_segment_count")) is not int
        or timing["dropped_segment_count"] != 0
        or not isinstance(timing.get("clock_boot_id"), str)
        or not timing["clock_boot_id"]
        or not isinstance(timing.get("clock_namespace"), str)
        or not timing["clock_namespace"]
        or type(timing.get("call_count")) is not int
    ):
        return None
    segments = timing.get("segments")
    if not isinstance(segments, list) or len(segments) < 2 or len(segments) != timing["call_count"]:
        return None
    previous_end = 0
    for index, segment in enumerate(segments, 1):
        kind = "finish" if index == len(segments) else "run"
        if not isinstance(segment, Mapping):
            return None
        start, end = segment.get("start_monotonic_ns"), segment.get("end_monotonic_ns")
        if (
            segment.get("kind") != kind
            or segment.get("status") != "completed"
            or type(segment.get("call_index")) is not int
            or segment["call_index"] != index
            or type(start) is not int
            or type(end) is not int
            or start <= 0
            or end < start
            or start < previous_end
        ):
            return None
        previous_end = end
    return segments[:-1]


def ordered_run_occurrences(
    records: list[Mapping[str, Any]], *, worker: bool
) -> list[int] | None:
    """Order complete run spans on one machine, checking each backend's sequence."""
    domains = set()
    spans = []
    for index, record in enumerate(records):
        runs = executor_runs(record)
        lineage = record.get("backend_lineage_id")
        sequence = record.get("backend_statement_sequence")
        host = record.get("worker_host") if worker else lineage
        if (
            not runs or not isinstance(host, str) or not host
            or not isinstance(lineage, str) or not lineage
            or type(sequence) is not int or sequence <= 0
        ):
            return None
        timing = record["executor_timing"]
        domains.add((host, timing["clock_boot_id"], timing["clock_namespace"]))
        spans.append((runs[0]["start_monotonic_ns"], runs[-1]["end_monotonic_ns"], index))
    if len(domains) != 1:
        return None

    spans.sort()
    last_sequence = {}
    previous_end = 0
    for start, end, index in spans:
        record = records[index]
        lineage = record["backend_lineage_id"]
        sequence = record["backend_statement_sequence"]
        if start >= end or start < previous_end or sequence <= last_sequence.get(lineage, 0):
            return None
        previous_end = end
        last_sequence[lineage] = sequence
    return [index for _, _, index in spans]


def refine_serial_equivalent_executions(
    graph: GraphBuilder,
    entries: list[dict[str, Any]],
    regional_attributes: list[Mapping[str, Any]],
    capture_quality: Mapping[str, Any] | None,
) -> bool:
    """Refine a closed task multiset only with recorded serial executor calls.

    The coordinator proves serial dispatch across the entire first-to-last
    Run span. Each worker host independently orders the same task's instances.
    Finish can be delayed until the cursor closes.
    """
    if not isinstance(capture_quality, Mapping) or capture_quality.get("status") != "complete":
        return False
    count = capture_quality.get("requested_node_count")
    failures = (
        "auto_explain_fallback_nodes", "capture_window_stop_failure_nodes",
        "classification_invariant_failure_nodes", "collection_failure_nodes",
        "hook_loss_nodes", "hook_loss_unknown_nodes", "invalid_event_nodes",
        "undrained_hook_queue_nodes",
    )
    if (
        type(count) is not int
        or count <= 0
        or type(capture_quality.get("collected_node_count")) is not int
        or capture_quality["collected_node_count"] != count
        or any(not value.get("source_remote_sql") for value in regional_attributes)
        or any(capture_quality.get(key) != [] for key in failures)
        or any(value.get("parent_link_status") != "explicit_root" for value in regional_attributes)
        or ordered_run_occurrences(regional_attributes, worker=False) is None
    ):
        return False

    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        candidate_ids = tuple(sorted(entry["candidate_scores"]))
        if len(candidate_ids) != len(regional_attributes):
            return False
        groups[candidate_ids].append(entry)
    worker_ranks = {}
    for repeated in groups.values():
        records = [graph.nodes[entry["worker_execution_id"]]["attributes"] for entry in repeated]
        order = ordered_run_occurrences(records, worker=True)
        if order is None:
            return False
        for rank, index in enumerate(order):
            worker_ranks[repeated[index]["worker_execution_id"]] = rank

    # Commit only a complete, bijective refinement. Never partially narrow a group.
    refined = [dict(entry) for entry in entries]
    refine_repeated_task_candidates_by_statement_order(graph, refined, worker_ranks)
    if any(not entry.get("candidate_refinement") or len(entry["candidate_scores"]) != 1
           for entry in refined):
        return False
    assigned_tasks = [next(iter(entry["candidate_scores"])) for entry in refined]
    if len(set(assigned_tasks)) != len(entries):
        return False
    for original, entry in zip(entries, refined):
        task = graph.nodes[next(iter(entry["candidate_scores"]))]["attributes"]
        regional = graph.nodes[task["regional_execution_id"]]["attributes"]
        worker = graph.nodes[entry["worker_execution_id"]]["attributes"]
        entry["candidate_refinement"].update(
            method="serialized_executor_calls_and_backend_order",
            identity_basis="inferred_serial_occurrence_not_propagated_statement_id",
            capture_quality_status="complete",
            regional_backend_lineage_id=regional["backend_lineage_id"],
            regional_executor_run=regional["executor_timing"]["segments"][0],
            worker_executor_run=worker["executor_timing"]["segments"][0],
        )
        for role, record in (("regional", regional), ("worker", worker)):
            segments = record["executor_timing"]["segments"]
            if len(segments) > 2:
                entry["candidate_refinement"][f"{role}_last_executor_run"] = segments[-2]
        original.update(entry)
    return True


def refine_repeated_task_candidates_by_statement_order(
    graph: GraphBuilder,
    entries: list[dict[str, Any]],
    worker_ranks: Mapping[str, int] | None = None,
) -> None:
    """Pair equal task shapes by occurrence after checking one-to-one cardinality.

    A closed equivalent group supplies ranks proven by host-local Run spans.
    Without those ranks worker statement sequences apply only within one lineage.
    """
    repeated_groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        candidate_ids = tuple(sorted(str(value) for value in entry["candidate_scores"]))
        if len(candidate_ids) > 1:
            repeated_groups[candidate_ids].append(entry)

    for candidate_ids, repeated_entries in repeated_groups.items():
        if len(repeated_entries) != len(candidate_ids):
            continue

        task_nodes = [graph.nodes[candidate_id] for candidate_id in candidate_ids]
        task_attributes = [node.get("attributes", {}) for node in task_nodes]
        task_shapes = {
            (
                str(attributes.get("source_text_sha256") or ""),
                str(attributes.get("worker_endpoint") or ""),
                str(attributes.get("task_id") or ""),
                str(attributes.get("shard_id") or ""),
                tuple(str(value) for value in attributes.get("inferred_shard_ids") or []),
            )
            for attributes in task_attributes
        }
        regional_sequences = [
            attributes.get("regional_backend_statement_sequence")
            for attributes in task_attributes
        ]
        regional_execution_ids = {
            str(attributes.get("regional_execution_id") or "")
            for attributes in task_attributes
        }
        worker_sequences = [
            entry.get("backend_statement_sequence") for entry in repeated_entries
        ]
        worker_lineages = {
            str(entry.get("backend_lineage_id") or "")
            for entry in repeated_entries
        }

        if (
            len(task_shapes) != 1
            or len(regional_execution_ids) != len(candidate_ids)
            or "" in regional_execution_ids
            or any(not isinstance(value, int) for value in regional_sequences)
            or len(set(regional_sequences)) != len(candidate_ids)
            or any(not isinstance(value, int) for value in worker_sequences)
            or (worker_ranks is None and len(set(worker_sequences)) != len(candidate_ids))
            or (worker_ranks is None and len(worker_lineages) != 1)
            or "" in worker_lineages
        ):
            continue

        ordered_tasks = sorted(
            zip(regional_sequences, candidate_ids, strict=True),
            key=lambda item: item[0],
        )
        ordered_workers = sorted(
            repeated_entries,
            key=lambda entry: (
                worker_ranks[entry["worker_execution_id"]]
                if worker_ranks is not None else entry["backend_statement_sequence"]
            ),
        )
        for occurrence, ((regional_sequence, task_id), entry) in enumerate(
            zip(ordered_tasks, ordered_workers, strict=True), start=1
        ):
            score = int(entry["candidate_scores"][task_id])
            entry["candidate_scores"] = {task_id: score}
            entry["candidate_refinement"] = {
                "method": "task_occurrence_order_within_backend_lineages",
                "occurrence": occurrence,
                "regional_backend_statement_sequence": regional_sequence,
                "worker_backend_statement_sequence": entry["backend_statement_sequence"],
                "worker_backend_lineage_id": entry["backend_lineage_id"],
            }


def materialize_runtime_task(
    graph: GraphBuilder,
    entry: Mapping[str, Any],
    worker_execution_id: str,
) -> bool:
    """Represent a task omitted from Citus' sampled EXPLAIN task list.

    Citus can report the full ``Task Count`` while retaining only one representative
    item in ``Tasks``. A query-scoped worker hook event with the same regional global
    PID and a known endpoint is direct evidence that the omitted task executed.
    """
    if not entry.get("can_materialize_runtime_task"):
        return False
    owner_ids = [str(value) for value in entry.get("runtime_task_owner_ids") or []]
    observation = entry.get("runtime_task_observation")
    if len(owner_ids) != 1 or not isinstance(observation, Mapping):
        return False
    task_id = graph.add_node(
        "citus_task",
        f"runtime-observed-task:{worker_execution_id}",
        observation,
    )
    graph.add_edge(
        owner_ids[0],
        task_id,
        "citus_task",
        {
            "identity_source": "worker_runtime_observation",
            "plan_task_record_available": False,
            "data_flow": {
                "direction": "target_to_source",
                "boundary": "worker_to_regional_coordinator",
                "rows": unavailable_row_measurement(
                    "runtime_task_result_row_count_not_reported"
                ),
                "bytes": task_payload_measurement(""),
            },
        },
    )
    graph.add_edge(
        task_id,
        worker_execution_id,
        "actual_worker_execution",
        {
            "correlation_method": "regional_global_pid_and_worker_runtime_observation",
            "identity_score": None,
            "data_flow": {
                "direction": "target_to_source",
                "boundary": "worker_backend_to_citus_task",
                "rows": unavailable_row_measurement(
                    "worker_plan_root_rows_are_reported_on_plan_edge"
                ),
                "bytes": task_payload_measurement(""),
            },
        },
    )
    return True


def unavailable_row_measurement(reason_code: str) -> dict[str, Any]:
    return {
        "availability": "unsupported",
        "value": None,
        "unit": "rows",
        "reason_code": reason_code,
        "measurement_kind": "observed",
        "source": "distributed_execution_trace",
    }


def nested_execution_parent_id(
    graph: GraphBuilder,
    regional_execution_ids: list[str],
    worker_relations: list[str],
) -> str:
    """Find the regional statement that owns a query-scoped nested execution.

    A regional backend may execute several FDW statements under one Citus global
    PID. Relation families keep nested worker statements attached to the correct
    regional statement without pretending that they are top-level task records.
    """
    if len(regional_execution_ids) == 1:
        return regional_execution_ids[0]
    worker_families = {
        relation_family(value) for value in worker_relations if relation_family(value)
    }
    if not worker_families:
        return ""
    candidates: list[str] = []
    for execution_id in regional_execution_ids:
        attributes = graph.nodes.get(execution_id, {}).get("attributes", {})
        source_sql = str(attributes.get("source_remote_sql") or "")
        source_families = sql_relation_families(source_sql)
        if worker_families & source_families:
            candidates.append(execution_id)
    return candidates[0] if len(candidates) == 1 else ""


def sql_relation_families(query_text: str) -> set[str]:
    """Return logical relation families named by FROM and JOIN clauses."""
    return {
        relation_family(relation)
        for _, relation in re.findall(
            r'(?i)\b(?:from|join)\s+(?:(?:"?([a-z_][\w$]*)"?)\s*\.\s*)?'
            r'"?([a-z_][\w$]*)"?',
            query_text,
        )
    }


def correlation_parent(entry: Mapping[str, Any], trace_id: str) -> str:
    regional_ids = list(entry.get("regional_execution_ids") or [])
    return str(regional_ids[0]) if len(regional_ids) == 1 else trace_id


def worker_evidence_role(query_text: str) -> str:
    normalized = normalize_sql(query_text)
    if normalized.startswith("begin transaction"):
        return "instrumentation_auxiliary"
    if "worker_save_query_explain_analyze(" in normalized:
        return "instrumentation_auxiliary"
    if "worker_last_saved_explain_analyze(" in normalized:
        return "instrumentation_auxiliary"
    return "execution_statement"
