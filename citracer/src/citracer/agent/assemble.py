from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from citracer.agent.collectors import hook_loss_counts_known
from citracer.core.clock import interval_alignment
from citracer.reconstruction.fdw_identity import fdw_branch_regions
from citracer.reconstruction.intermediate_results import build_citus_intermediate_lifecycle
from citracer.reconstruction.plans import (
    TASK_SQL_KEYS,
    WORKER_KEYS,
    correlation_sql_hash,
    distributed_subplans,
    first_text,
    plan_root,
    planned_task_count as declared_citus_task_count,
    remote_sql_hashes,
    task_instances,
)
from citracer.core.sql import normalize_sql, trace_identity_matches

GAC_ROLES = {"gac", "analytics", "analytics_client"}
REGIONAL_ROLES = {"regional", "coordinator"}
WORKER_ROLES = {"worker"}


def assemble_trace_bundle(
    capture_root: Path,
    *,
    trace_token: str,
    capture_membership_token: str | None = None,
    execution_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    distributed = read_object(capture_root / "distributed-capture.json")
    node_payloads = load_node_payloads(capture_root, distributed)
    clock_alignment = dict(distributed.get("clock_alignment") or {})

    gac_documents: list[tuple[dict[str, Any], dict[str, Any]]] = []
    regional_documents: list[tuple[dict[str, Any], dict[str, Any]]] = []
    worker_documents: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for payload in node_payloads.values():
        node = payload["node"]
        role = str(node.get("node_role") or "")
        target = (
            gac_documents
            if role in GAC_ROLES
            else regional_documents
            if role in REGIONAL_ROLES
            else worker_documents
            if role in WORKER_ROLES
            else None
        )
        if target is not None:
            target.extend((node, document) for document in payload["plan_documents"])

    gac_candidates = [
        (node, document)
        for node, document in gac_documents
        if application_belongs(document, trace_token)
        and int(document.get("nesting_level") or 0) == 0
    ]
    if not gac_candidates:
        raise ValueError(f"no root GAC plan document belongs to {trace_token}")
    if len(gac_candidates) != 1:
        raise ValueError(
            "one Citracer run must contain exactly one root GAC statement: "
            f"trace={trace_token}, roots={len(gac_candidates)}"
        )
    gac_node, gac_document = gac_candidates[0]

    workers_by_region_and_gpid: dict[
        tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]
    ] = defaultdict(list)
    for node, document in worker_documents:
        require_consistent_direct_global_pid(document, node=node)
        global_pid = document.get("global_pid")
        if isinstance(global_pid, int):
            workers_by_region_and_gpid[(str(node.get("logical_region")), global_pid)].append(
                (node, document)
            )

    logical_regions = captured_logical_regions(node_payloads)
    branch_regions = fdw_branch_regions(
        gac_document.get("network_observation") or {},
        [payload["node"] for payload in node_payloads.values()],
    )
    expected_remote_sql_hashes = remote_sql_hashes(gac_document.get("plan"))
    expected_fdw_invocations = gac_fdw_invocation_counts(
        gac_document.get("plan"), logical_regions, branch_regions
    )
    remote_sql_by_region_and_hash = gac_remote_sql_by_region_and_hash(
        gac_document.get("plan"), logical_regions, branch_regions
    )
    membership_token = capture_membership_token or trace_token
    regional_window_candidates = [
        (node, document)
        for node, document in regional_documents
        if capture_window_belongs(document, membership_token)
    ]
    regional_trace_documents = [
        (node, document)
        for node, document in regional_documents
        if application_name_belongs(document, trace_token)
    ]
    regional_membership_documents = [
        (node, document)
        for node, document in regional_documents
        if capture_window_belongs(document, membership_token)
        or application_name_belongs(document, trace_token)
    ]
    regional_trace_candidates = [
        (node, document)
        for node, document in regional_trace_documents
        if regional_root_document(document)
        and regional_document_belongs(document, expected_remote_sql_hashes)
    ]
    if regional_trace_candidates:
        regional_selected = regional_trace_candidates
        regional_correlation_method = "explicit_fdw_application_trace"
    else:
        regional_selected = [
            (node, document)
            for node, document in regional_window_candidates
            if regional_document_belongs(document, expected_remote_sql_hashes)
        ]
        regional_selected = resolve_regional_candidate_ambiguity(
            regional_selected,
            node_payloads,
            trace_token,
            expected_fdw_invocations,
            gac_network_observation=gac_document.get("network_observation"),
        )
        regional_correlation_method = (
            "capture_window_remote_sql_cursor_and_fdw_socket_lineage"
            if observed_fdw_socket_endpoints(gac_document.get("network_observation"))
            else "capture_window_and_exact_remote_sql_hash"
        )

    batch_global_pid_claims = infer_batch_global_pid_claims(
        gac_documents,
        regional_documents,
        workers_by_region_and_gpid,
    )

    regional_records: list[dict[str, Any]] = []
    selected_gpids: set[tuple[str, int]] = set()
    for node, document in regional_selected:
        region = str(node.get("logical_region") or "")
        require_consistent_direct_global_pid(document, node=node)
        node_payload = node_payloads.get(str(node.get("node_id") or ""), {})
        direct_global_pid = direct_citus_global_pid(document)
        sampled_gpids = sampled_global_pids_for_document(
            node_payload.get("activity_samples") or [],
            document,
            trace_token,
        )
        if (
            not sampled_gpids
            and regional_correlation_method
            == "capture_window_remote_sql_cursor_and_fdw_socket_lineage"
        ):
            sampled_gpids = sampled_global_pids_for_document(
                node_payload.get("activity_samples") or [],
                document,
                None,
            )
        if direct_global_pid is None and len(sampled_gpids) > 1:
            raise ValueError(
                "regional activity samples map one statement to multiple Citus global PIDs: "
                f"region={region}, candidates={sorted(sampled_gpids)}"
            )
        sampled_global_pid = next(iter(sampled_gpids), None)
        internal_documents = regional_internal_documents(
            node,
            document,
            regional_membership_documents,
        )
        global_pids, global_pid_method = infer_regional_global_pids(
            document,
            internal_documents,
            region,
            workers_by_region_and_gpid,
            coordinator_endpoint=str(
                node.get("database_endpoint") or node.get("node_id") or ""
            ),
            preferred_global_pid=(
                direct_global_pid
                if direct_global_pid is not None
                else (
                    sampled_global_pid
                    if sampled_global_pid is not None
                    else batch_global_pid_claims.get((trace_token, region))
                )
            ),
            preferred_method=(
                "direct_citus_backend_gpid"
                if direct_global_pid is not None
                else (
                    "sampled_citus_stat_activity"
                    if sampled_global_pid is not None
                    else "batch_trace_joint_task_sql_assignment"
                )
            ),
            excluded_global_pids={
                global_pid
                for (candidate_trace, candidate_region), global_pid in (
                    batch_global_pid_claims.items()
                )
                if candidate_trace != trace_token and candidate_region == region
            },
        )
        selected_gpids.update((region, global_pid) for global_pid in global_pids)
        cursor_query = str(document.get("plan", {}).get("Query Text") or "")
        observed_source_sql = remote_sql_from_cursor_query(cursor_query)
        observed_source_hash = (
            correlation_sql_hash(observed_source_sql)
            if observed_source_sql
            else str(document.get("correlation_text_sha256") or "")
        )
        if observed_source_sql and observed_source_hash in expected_remote_sql_hashes:
            source_remote_sql = observed_source_sql
        else:
            source_remote_sql = (
                remote_sql_by_region_and_hash.get((region, observed_source_hash), "")
                or observed_source_sql
            )
        statement_sequence = optional_int(document.get("backend_statement_sequence"))
        backend_lineage_id = backend_lineage_id_for(node, document)
        regional_records.append(
            {
                "schema_version": document.get("schema_version"),
                "source": document.get("source"),
                "executor_timing": document.get("executor_timing"),
                "parent_link_status": document.get("parent_link_status"),
                "region": region,
                "coordinator_endpoint": str(
                    node.get("database_endpoint") or node.get("node_id") or ""
                ),
                "global_pid": str(global_pids[0]),
                "global_pids": [str(value) for value in global_pids],
                "global_pid_correlation_method": global_pid_method,
                "global_pid_source": document.get("global_pid_source"),
                "citus_backend_global_pid": direct_global_pid,
                "sampled_citus_global_pids": sorted(sampled_gpids),
                "activity_sample_matches_direct_global_pid": (
                    None
                    if direct_global_pid is None or not sampled_gpids
                    else direct_global_pid in sampled_gpids
                ),
                "source_remote_sql": source_remote_sql,
                "source_remote_sql_sha256": observed_source_hash or None,
                "fdw_cursor_number": (
                    optional_int(document.get("fdw_cursor_number"))
                    or fdw_cursor_number(cursor_query)
                ),
                "backend_statement_sequence": statement_sequence,
                "parent_backend_statement_sequence": document.get(
                    "parent_backend_statement_sequence"
                ),
                "backend_started_at_unix": document.get(
                    "backend_started_at_unix"
                ),
                "backend_lineage_id": backend_lineage_id,
                "regional_statement_instance_id": (
                    f"{backend_lineage_id}:{statement_sequence}"
                    if backend_lineage_id is not None and statement_sequence is not None
                    else None
                ),
                "plan": document["plan"],
                "coordinator_pid": str(document.get("pid") or ""),
                "application_name": str(document.get("application_name") or ""),
                "capture_trace_id": str(document.get("trace_id") or ""),
                "capture_window_id": str(
                    document.get("capture_window_id") or ""
                ),
                "settings_snapshot_id": document.get("settings_snapshot_id"),
                "effective_settings": document.get("effective_settings") or {},
                "result_observation": document.get("result_observation"),
                "activity_interval": activity_interval_for_document(
                    node_payload.get("activity_samples") or [],
                    document,
                    global_pid=int(global_pids[0]),
                    source="citus_stat_activity",
                ),
                "citus_internal_stage_plans": regional_stage_plans(
                    internal_documents,
                    node,
                    clock_alignment,
                    outer_plan=document["plan"],
                ),
                "citus_internal_event_summary": dict(
                    sorted(Counter(
                        str(candidate.get("capture_role") or "unknown")
                        for candidate in internal_documents
                    ).items())
                ),
                **timing_fields(document, node, clock_alignment),
            }
        )

    if not regional_records and expected_remote_sql_hashes:
        raise ValueError(
            "no regional plan document has both capture membership and an exact "
            f"GAC Remote SQL match for {trace_token}"
        )
    if not expected_remote_sql_hashes:
        regional_correlation_method = "not_applicable_no_remote_sql"

    worker_records: list[dict[str, Any]] = []
    coordinator_task_records: list[dict[str, Any]] = []
    worker_lineage_documents = [
        (node, document)
        for node, document in worker_documents
        if isinstance(document.get("global_pid"), int)
        and (
            str(node.get("logical_region") or ""),
            int(document["global_pid"]),
        )
        in selected_gpids
    ]
    expected_task_hashes = planned_task_hashes_by_lineage(regional_records)
    if any(
        document.get("capture_role") == "task_plan"
        for _, document in worker_lineage_documents
    ):
        selected_worker_documents = [
            (node, document)
            for node, document in worker_lineage_documents
            if worker_document_is_task_evidence(
                node,
                document,
                expected_task_hashes,
            )
        ]
    else:
        selected_worker_documents = worker_lineage_documents
    coordinator_documents = coordinator_task_documents(
        regional_documents, regional_selected, selected_gpids
    )
    for node, document in [*selected_worker_documents, *coordinator_documents]:
        global_pid = (
            direct_citus_global_pid(document)
            if node.get("node_role") in REGIONAL_ROLES
            else document.get("global_pid")
        )
        region = str(node.get("logical_region") or "")
        plan = document.get("plan")
        if not isinstance(plan, dict):
            continue
        worker_records.append(
            {
                "schema_version": document.get("schema_version"),
                "source": document.get("source"),
                "executor_timing": document.get("executor_timing"),
                "parent_link_status": document.get("parent_link_status"),
                "region": region,
                "global_pid": str(global_pid),
                "global_pid_source": document.get("global_pid_source"),
                "citus_backend_global_pid": document.get(
                    "citus_backend_global_pid"
                ),
                "global_pid_consistent": document.get("global_pid_consistent"),
                "worker_pid": str(document.get("pid") or ""),
                "backend_started_at_unix": document.get(
                    "backend_started_at_unix"
                ),
                "backend_lineage_id": backend_lineage_id_for(node, document),
                "backend_statement_sequence": optional_int(
                    document.get("backend_statement_sequence")
                ),
                "parent_backend_statement_sequence": optional_int(
                    document.get("parent_backend_statement_sequence")
                ),
                "database_oid": document.get("database_oid"),
                "user_oid": document.get("user_oid"),
                "query_id": str(
                    plan.get("Query Identifier") or document.get("query_id") or "unknown"
                ),
                "query_text": str(plan.get("Query Text") or ""),
                "source_text_sha256": document.get("source_text_sha256"),
                "correlation_text_sha256": document.get(
                    "correlation_text_sha256"
                ),
                "capture_role": document.get("capture_role"),
                "settings_snapshot_id": document.get("settings_snapshot_id"),
                "effective_settings": document.get("effective_settings") or {},
                "result_observation": document.get("result_observation"),
                "plan": plan,
                "worker_host": str(node.get("node_id") or ""),
                "worker_endpoint": str(node.get("database_endpoint") or node.get("node_id") or ""),
                "activity_interval": activity_interval_for_document(
                    node_payloads.get(str(node.get("node_id") or ""), {}).get(
                        "activity_samples"
                    )
                    or [],
                    document,
                    global_pid=int(global_pid),
                    source="pg_stat_activity",
                ),
                **timing_fields(document, node, clock_alignment),
            }
        )
        if node.get("node_role") in REGIONAL_ROLES:
            record = worker_records.pop()
            record["execution_site"] = "regional_coordinator"
            record["coordinator_pid"] = record.pop("worker_pid")
            record["coordinator_host"] = record.pop("worker_host")
            record["coordinator_endpoint"] = record.pop("worker_endpoint")
            coordinator_task_records.append(record)

    gac_timing = timing_fields(gac_document, gac_node, clock_alignment)
    gac_payload = node_payloads.get(str(gac_node.get("node_id") or ""), {})
    gac_metadata = gac_payload.get("postgres_metadata")
    raw_fdw_async_context = (
        gac_metadata.get("fdw_async_context")
        if isinstance(gac_metadata, dict)
        else None
    )
    fdw_async_context = normalize_fdw_async_context(raw_fdw_async_context)
    query_timing = {
        "gac_started_at_unix": gac_document.get("started_at_unix"),
        "gac_finished_at_unix": gac_document.get("completed_at_unix"),
        "normalized_gac_started_at_unix": gac_timing.get(
            "normalized_started_at_unix"
        ),
        "normalized_gac_finished_at_unix": gac_timing.get(
            "normalized_finished_at_unix"
        ),
        "gac_duration_ms": gac_document.get("duration_ms"),
        "source": gac_document.get("timing_source"),
        "clock_alignment": gac_timing.get("clock_alignment"),
    }
    context = dict(execution_context or {})
    context.setdefault("topology", topology_from_nodes(node_payloads))
    context.setdefault(
        "postgres_nodes",
        {
            node_id: {
                "node_role": payload.get("node", {}).get("node_role"),
                "logical_region": payload.get("node", {}).get("logical_region"),
                "metadata": payload.get("postgres_metadata") or {},
            }
            for node_id, payload in sorted(node_payloads.items())
        },
    )
    context.setdefault(
        "target_backend_settings",
        target_backend_settings_context(
            gac_node,
            gac_document,
            regional_records,
            worker_records,
        ),
    )
    context.setdefault("fdw_options", fdw_async_context)
    capture_diagnostics = {
        node_id: payload["capture_diagnostics"]
        for node_id, payload in sorted(node_payloads.items())
    }
    executor_lifecycle = {
        node_id: payload["lifecycle_events"]
        for node_id, payload in sorted(node_payloads.items())
        if payload.get("lifecycle_events")
    }
    capture_quality = summarize_capture_quality(node_payloads, distributed)
    citus_intermediate_lifecycle = build_citus_intermediate_lifecycle(
        node_payloads,
        selected_gpids,
        clock_alignment,
    )
    return {
        "trace_token": trace_token,
        "capture_membership_token": membership_token,
        "query_run_id": trace_token,
        "gac_plan": gac_document["plan"],
        "executor_timing": gac_document.get("executor_timing"),
        "settings_snapshot_id": gac_document.get("settings_snapshot_id"),
        "effective_settings": gac_document.get("effective_settings") or {},
        "gac_network_observation": gac_document.get("network_observation"),
        "regional_plans": regional_records,
        "worker_actual_plans": worker_records,
        "coordinator_task_plans": coordinator_task_records,
        "query_timing": query_timing,
        "clock_alignment": clock_alignment,
        "fdw_async_context": fdw_async_context,
        "citus_intermediate_lifecycle": citus_intermediate_lifecycle,
        "instrumentation": {
            "collector_transport": "distributed_node_agents",
            "host_metrics_query_attributed": False,
            "plan_source_by_node": {
                node_id: payload["plan_source"]
                for node_id, payload in sorted(node_payloads.items())
            },
            "capture_quality": capture_quality,
            "raw_logs_retained": any(
                payload["raw_log_retained"] for payload in node_payloads.values()
            ),
        },
        "correlation": {
            "gac": {
                "observed_document_count": len(gac_documents),
                "candidate_count": len(gac_candidates),
                "selected_count": 1,
                "non_root_document_count": len(gac_documents) - 1,
                "method": "explicit_session_trace",
            },
            "regional": {
                "observed_document_count": len(regional_documents),
                "candidate_count": len(regional_window_candidates),
                "explicit_trace_document_count": len(regional_trace_documents),
                "explicit_trace_candidate_count": len(regional_trace_candidates),
                "selected_count": len(regional_selected),
                "rejected_count": len(regional_window_candidates) - len(regional_selected),
                "outside_capture_membership_count": len(regional_documents)
                - len(regional_window_candidates),
                "expected_remote_sql_count": len(expected_remote_sql_hashes),
                "window_candidates_require_exact_remote_sql_hash": True,
                "method": regional_correlation_method,
            },
            "worker": {
                "observed_document_count": len(worker_documents),
                "candidate_count": len(worker_documents),
                "lineage_accepted_count": len(worker_lineage_documents),
                "selected_count": len(selected_worker_documents),
                "supporting_event_count": len(worker_lineage_documents)
                - len(selected_worker_documents),
                "rejected_foreign_count": len(worker_documents)
                - len(worker_lineage_documents),
                "identity_fields": [
                    "regional_application_trace",
                    "logical_region",
                    "citus_global_pid",
                    "database_oid",
                    "backend_pid",
                    "backend_started_at_unix",
                    "query_id",
                    "task_sql_hash",
                ],
                "query_id_or_sql_hash_alone_is_sufficient": False,
                "method": "global_pid_lineage_then_task_plan_classification",
            },
        },
        "capture_diagnostics": capture_diagnostics,
        "executor_lifecycle": executor_lifecycle,
        "execution_context": context,
        "distributed_capture": {
            "schema_version": distributed.get("schema_version"),
            "node_count": len(node_payloads),
            "manifest_ref": "distributed-capture.json",
            "gac_node_id": gac_node.get("node_id"),
        },
    }


def target_backend_settings_context(
    gac_node: dict[str, Any],
    gac_document: dict[str, Any],
    regional_records: list[dict[str, Any]],
    worker_records: list[dict[str, Any]],
) -> dict[str, Any]:
    gac = {
        "node_id": gac_node.get("node_id"),
        "backend_pid": gac_document.get("pid"),
        "settings_snapshot_id": gac_document.get("settings_snapshot_id"),
        "effective_settings": gac_document.get("effective_settings") or {},
    }
    regional = [
        {
            "region": record.get("region"),
            "backend_pid": record.get("coordinator_pid"),
            "settings_snapshot_id": record.get("settings_snapshot_id"),
            "effective_settings": record.get("effective_settings") or {},
        }
        for record in regional_records
    ]
    workers = [
        {
            "region": record.get("region"),
            "worker_host": record.get("worker_host"),
            "backend_pid": record.get("worker_pid"),
            "settings_snapshot_id": record.get("settings_snapshot_id"),
            "effective_settings": record.get("effective_settings") or {},
        }
        for record in worker_records
    ]
    records = [gac, *regional, *workers]
    observed = sum(bool(record.get("settings_snapshot_id")) for record in records)
    expected = len(records)
    coverage_status = (
        "complete" if observed == expected else "partial" if observed else "unavailable"
    )
    return {
        "gac": gac,
        "regional": regional,
        "workers": workers,
        "availability": "observed" if observed else "unsupported",
        "reason_code": (
            None
            if observed == expected
            else "target_backend_settings_partial"
            if observed
            else "legacy_hook_event_without_target_backend_settings"
        ),
        "coverage": {
            "expected_backend_count": expected,
            "observed_backend_count": observed,
            "status": coverage_status,
        },
    }


def load_node_payloads(
    capture_root: Path, distributed: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    nodes = distributed.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("distributed capture has no nodes object")
    result: dict[str, dict[str, Any]] = {}
    for node_id, record in nodes.items():
        if not isinstance(record, dict) or not isinstance(record.get("capture"), dict):
            raise ValueError(f"invalid distributed capture node record: {node_id}")
        capture = record["capture"]
        node = capture.get("node")
        capture_id = str(capture.get("capture_id") or "")
        if not isinstance(node, dict) or not capture_id:
            raise ValueError(f"node record lacks identity or capture ID: {node_id}")
        capture_dir = capture_root / str(node_id) / capture_id
        auto_explain_documents: list[dict[str, Any]] = []
        hook_documents: list[dict[str, Any]] = []
        lifecycle_events: list[dict[str, Any]] = []
        diagnostics: list[dict[str, Any]] = []
        metadata_path = capture_dir / "postgres-metadata.json"
        postgres_metadata = read_object(metadata_path) if metadata_path.is_file() else {}
        activity_path = capture_dir / "postgres-activity.jsonl"
        activity_samples = read_activity_samples(activity_path)
        plan_paths = [
            *sorted(capture_dir.glob("auto-explain-*.json")),
            *sorted(capture_dir.glob("postgres-hook-events.json")),
        ]
        for path in plan_paths:
            payload = read_object(path)
            raw_documents = payload.get("documents")
            if isinstance(raw_documents, list):
                target_documents = (
                    hook_documents
                    if path.name == "postgres-hook-events.json"
                    else auto_explain_documents
                )
                target_documents.extend(
                    item for item in raw_documents if isinstance(item, dict)
                )
            raw_lifecycle = payload.get("lifecycle_events")
            if path.name == "postgres-hook-events.json" and isinstance(
                raw_lifecycle, list
            ):
                lifecycle_events.extend(
                    item for item in raw_lifecycle if isinstance(item, dict)
                )
            diagnostics.append(
                {
                    "artifact": path.name,
                    "mode": payload.get("mode"),
                    "inspected_size_bytes": payload.get("inspected_size_bytes"),
                    "selected_size_bytes": payload.get("selected_size_bytes"),
                    "parsed_document_count": payload.get("parsed_document_count"),
                    "selected_document_count": payload.get("selected_document_count"),
                    "selected_lifecycle_event_count": payload.get(
                        "selected_lifecycle_event_count"
                    ),
                    "event_classification": payload.get("event_classification"),
                    "queue_status_delta": payload.get("queue_status_delta"),
                    "queue_pressure": payload.get("queue_pressure"),
                    "transport_loss": payload.get("transport_loss"),
                    "queue_drain_status": payload.get("queue_drain_status"),
                    "activation": payload.get("activation"),
                    "cleanup": payload.get("cleanup"),
                    "invalid_event_count": len(payload.get("invalid_events") or []),
                }
            )
        documents = hook_documents or auto_explain_documents
        result[str(node_id)] = {
            "node": node,
            "plan_documents": documents,
            "plan_source": (
                "postgres_executor_hook"
                if hook_documents
                else "postgres_auto_explain"
                if auto_explain_documents
                else "unavailable"
            ),
            "crosscheck_document_count": (
                len(auto_explain_documents) if hook_documents else 0
            ),
            "capture_diagnostics": diagnostics,
            "lifecycle_events": lifecycle_events,
            "postgres_metadata": postgres_metadata,
            "activity_samples": activity_samples,
            "raw_log_retained": any(capture_dir.glob("postgres-log-*.log")),
        }
    return result


def infer_global_pid(
    regional_document: dict[str, Any],
    region: str,
    workers: dict[tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]],
) -> int:
    candidates = exact_global_pid_candidates(regional_document, region, workers)
    if len(candidates) != 1:
        raise ValueError(
            "regional execution does not have one exact worker global_pid match: "
            f"region={region}, candidates={candidates}"
        )
    return candidates[0]


def resolve_regional_candidate_ambiguity(
    candidates: list[tuple[dict[str, Any], dict[str, Any]]],
    node_payloads: dict[str, dict[str, Any]],
    trace_token: str,
    expected_fdw_invocations: Counter[tuple[str, str, int | None]],
    *,
    gac_network_observation: dict[str, Any] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Select each expected FDW invocation without merging repeated SQL branches.

    A broad regional capture window can observe an unrelated execution of the
    same FDW SQL. A postgres_fdw cursor number distinguishes repeated scans on
    one remote session. When that direct identity is absent or repeated, sampled
    backend/global-PID membership must identify one candidate; SQL text and
    region alone never choose arbitrarily.
    """
    grouped: dict[
        tuple[str, str], list[tuple[dict[str, Any], dict[str, Any]]]
    ] = defaultdict(list)
    for node, document in candidates:
        region = str(node.get("logical_region") or "")
        source_hash, _cursor_number = regional_document_invocation_identity(document)
        grouped[(region, source_hash)].append((node, document))

    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for (region, source_hash), group in grouped.items():
        expected_for_group = {
            cursor_number: count
            for (expected_region, expected_hash, cursor_number), count in (
                expected_fdw_invocations.items()
            )
            if expected_region == region and expected_hash == source_hash
        }
        expected_total = sum(expected_for_group.values())
        if expected_total == 0:
            continue
        expected_by_cursor = {
            cursor_number: count
            for cursor_number, count in expected_for_group.items()
            if cursor_number is not None
        }
        if expected_by_cursor:
            cursor_selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for cursor_number, expected_count in sorted(expected_by_cursor.items()):
                cursor_group = [
                    candidate
                    for candidate in group
                    if regional_document_invocation_identity(candidate[1])[1]
                    == cursor_number
                ]
                if expected_count == 1 and len(cursor_group) == 1:
                    cursor_selected.extend(cursor_group)
                    continue
                socket_matched = fdw_socket_matched_regional_candidates(
                    cursor_group,
                    node_payloads,
                    gac_network_observation,
                )
                if expected_count == 1 and len(socket_matched) >= 1 and (
                    len(socket_matched) == 1
                    or single_backend_session(socket_matched)
                ):
                    cursor_selected.extend(socket_matched)
                    continue
                sampled = sampled_regional_candidates(
                    cursor_group, node_payloads, trace_token
                )
                if expected_count == 1 and len(sampled) >= 1 and (
                    len(sampled) == 1 or single_backend_session(sampled)
                ):
                    cursor_selected.extend(sampled)
                    continue
                raise ValueError(
                    "regional capture does not uniquely identify an expected FDW "
                    "cursor invocation: "
                    f"region={region}, source_hash={source_hash}, "
                    f"cursor_number={cursor_number}, expected={expected_count}, "
                    f"candidates={len(cursor_group)}, sampled_candidates={len(sampled)}"
                )
            selected.extend(cursor_selected)
            continue
        if expected_total != 1:
            raise ValueError(
                "regional capture cannot distinguish repeated FDW invocations "
                "without cursor identity: "
                f"region={region}, source_hash={source_hash}, "
                f"expected={expected_total}, candidates={len(group)}"
            )
        if len(group) == 1:
            selected.extend(group)
            continue
        socket_matched = fdw_socket_matched_regional_candidates(
            group,
            node_payloads,
            gac_network_observation,
        )
        if len(socket_matched) == 1:
            selected.extend(socket_matched)
            continue
        sampled = sampled_regional_candidates(group, node_payloads, trace_token)
        if len(sampled) != 1:
            raise ValueError(
                "regional capture contains indistinguishable executions of the same "
                "remote SQL: "
                f"region={region}, source_hash={source_hash}, "
                f"candidates={len(group)}, sampled_candidates={len(sampled)}"
            )
        selected.extend(sampled)
    return selected


def single_backend_session(
    candidates: list[tuple[dict[str, Any], dict[str, Any]]],
) -> bool:
    """Return True when repeated cursor invocations share one remote backend."""
    sessions = {
        (
            str(node.get("node_id") or ""),
            backend_lineage_id_for(node, document) or str(document.get("pid") or ""),
        )
        for node, document in candidates
    }
    return len(sessions) == 1 and bool(next(iter(sessions))[1])


def observed_fdw_socket_endpoints(
    observation: dict[str, Any] | None,
) -> set[tuple[str, int, str, int]]:
    """Return GAC-local to regional-remote TCP endpoints with direct coverage."""
    if not isinstance(observation, dict) or observation.get("availability") != "observed":
        return set()
    result: set[tuple[str, int, str, int]] = set()
    for branch in observation.get("fdw_branches") or []:
        if not isinstance(branch, dict) or branch.get("availability") != "observed":
            continue
        local_address = str(branch.get("local_address") or "")
        remote_address = str(branch.get("remote_address") or "")
        local_port = optional_int(branch.get("local_port"))
        remote_port = optional_int(branch.get("remote_port"))
        if local_address and remote_address and local_port is not None and remote_port is not None:
            result.add((local_address, local_port, remote_address, remote_port))
    return result


def fdw_socket_matched_regional_candidates(
    candidates: list[tuple[dict[str, Any], dict[str, Any]]],
    node_payloads: dict[str, dict[str, Any]],
    observation: dict[str, Any] | None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Match a remote postgres_fdw backend to the traced GAC TCP socket."""
    endpoints = observed_fdw_socket_endpoints(observation)
    if not endpoints:
        return []
    matched = []
    for node, document in candidates:
        regional_address = str(node.get("database_endpoint") or "").split(":", 1)[0]
        candidate_endpoints = {
            (local_address, local_port)
            for local_address, local_port, remote_address, _remote_port in endpoints
            if not regional_address or remote_address == regional_address
        }
        if not candidate_endpoints:
            continue
        document_pid = optional_int(document.get("pid"))
        payload = node_payloads.get(str(node.get("node_id") or ""), {})
        found = False
        for sample in payload.get("activity_samples") or []:
            if not sample_overlaps_document(sample, document):
                continue
            for activity in sample.get("activities") or []:
                if not isinstance(activity, dict):
                    continue
                if document_pid is not None and optional_int(activity.get("pid")) != document_pid:
                    continue
                client_address = str(activity.get("client_addr") or "")
                client_port = optional_int(activity.get("client_port"))
                if client_port is not None and (client_address, client_port) in candidate_endpoints:
                    found = True
                    break
            if found:
                break
        if found:
            matched.append((node, document))
    return matched


def sampled_regional_candidates(
    candidates: list[tuple[dict[str, Any], dict[str, Any]]],
    node_payloads: dict[str, dict[str, Any]],
    trace_token: str,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    sampled = []
    for node, document in candidates:
        payload = node_payloads.get(str(node.get("node_id") or ""), {})
        gpids = sampled_global_pids_for_document(
            payload.get("activity_samples") or [],
            document,
            trace_token,
        )
        if len(gpids) == 1:
            sampled.append((node, document))
    return sampled


def exact_global_pid_candidates(
    regional_document: dict[str, Any],
    region: str,
    workers: dict[tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]],
) -> list[int]:
    plan = regional_document.get("plan")
    expected = Counter(
        normalize_sql(first_text(task, TASK_SQL_KEYS))
        for _ordinal, task, _path in task_instances(plan)
        if first_text(task, TASK_SQL_KEYS)
    )
    expected_hashes = Counter(
        correlation_sql_hash(first_text(task, TASK_SQL_KEYS))
        for _ordinal, task, _path in task_instances(plan)
        if first_text(task, TASK_SQL_KEYS)
    )
    hash_candidates: list[int] = []
    text_candidates: list[int] = []
    for (candidate_region, global_pid), records in workers.items():
        if candidate_region != region:
            continue
        observed_hashes = Counter(
            str(
                document.get("correlation_text_sha256")
                or document.get("source_text_sha256")
                or ""
            )
            for _node, document in records
            if document.get("correlation_text_sha256")
            or document.get("source_text_sha256")
        )
        hash_matches = sum(
            min(count, observed_hashes.get(source_hash, 0))
            for source_hash, count in expected_hashes.items()
        )
        if expected_hashes and hash_matches == sum(expected_hashes.values()):
            hash_candidates.append(global_pid)
        observed = Counter(
            normalize_sql(str(document.get("plan", {}).get("Query Text") or ""))
            for _node, document in records
            if document.get("plan", {}).get("Query Text")
        )
        matched = sum(min(count, observed.get(query, 0)) for query, count in expected.items())
        if expected and matched == sum(expected.values()):
            text_candidates.append(global_pid)
    return sorted(set(hash_candidates or text_candidates))


def infer_regional_global_pids(
    regional_document: dict[str, Any],
    internal_documents: list[dict[str, Any]],
    region: str,
    workers: dict[tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]],
    *,
    coordinator_endpoint: str = "",
    preferred_global_pid: int | None = None,
    preferred_method: str = "batch_trace_joint_task_sql_assignment",
    excluded_global_pids: set[int] | None = None,
) -> tuple[list[int], str]:
    """Resolve worker execution identity without flattening a Citus stage graph.

    Ordinary distributed plans expose task SQL and retain the exact matcher. A
    repartition plan intentionally hides its task list, so the fallback selects
    the unique worker global PID carrying substantive data-stage plans. Raw
    capture remains available when that signature is not unique.
    """
    candidates = exact_global_pid_candidates(regional_document, region, workers)
    if preferred_global_pid is not None and (
        preferred_global_pid in candidates
        or (region, preferred_global_pid) in workers
    ):
        return [preferred_global_pid], preferred_method
    # A foreign table can name an ordinary table on the regional coordinator.
    # Its measured backend and cursor are sufficient; no Citus worker ran.
    if (
        preferred_global_pid is not None
        and preferred_global_pid == direct_citus_global_pid(regional_document)
        and not internal_documents
        and is_local_postgres_plan(plan_root(regional_document.get("plan")))
    ):
        return [preferred_global_pid], "direct_citus_backend_gpid_local_plan"
    if (
        preferred_global_pid is not None
        and all_declared_tasks_are_coordinator_local(
            regional_document,
            coordinator_endpoint,
        )
    ):
        return [
            preferred_global_pid
        ], "direct_citus_backend_gpid_coordinator_local_tasks"
    remaining = [
        value for value in candidates if value not in (excluded_global_pids or set())
    ]
    if len(remaining) == 1:
        method = (
            "exact_task_sql_hash"
            if len(candidates) == 1
            else "batch_trace_exclusion_after_joint_assignment"
        )
        return remaining, method

    if not has_repartition_stage(regional_document, internal_documents):
        raise ValueError(
            "regional execution has no exact worker identity and no observable "
            f"Citus repartition stage: region={region}"
        )
    substantive_gpids: set[int] = set()
    for (candidate_region, global_pid), records in workers.items():
        if candidate_region != region:
            continue
        if any(substantive_worker_stage(document) for _node, document in records):
            substantive_gpids.add(global_pid)
    if not substantive_gpids:
        raise ValueError(f"repartition execution has no substantive worker stages: region={region}")
    if len(substantive_gpids) != 1:
        raise ValueError(
            "repartition execution does not have one unique substantive worker lineage: "
            f"region={region}, global_pids={sorted(substantive_gpids)}"
        )
    return sorted(substantive_gpids), "unique_substantive_repartition_worker_lineage"


def is_local_postgres_plan(operator: Mapping[str, Any] | None) -> bool:
    """Recognize a measured native plan down to its local inputs."""
    if not isinstance(operator, Mapping) or operator.get("Actual Loops") is None:
        return False
    node_type = operator.get("Node Type")
    if not node_type or node_type in {"Foreign Scan", "Custom Scan", "Function Scan"}:
        return False
    if any(key in operator for key in ("Distributed Query", "Custom Plan Provider", "Tasks")):
        return False
    children = operator.get("Plans", [])
    if not isinstance(children, list):
        return False
    if children:
        return all(is_local_postgres_plan(child) for child in children)
    if node_type in {"Result", "Values Scan", "CTE Scan", "WorkTable Scan", "Named Tuplestore Scan"}:
        return True
    return bool(operator.get("Relation Name") or operator.get("Index Name")) and node_type in {
        "Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Index Scan",
        "Sample Scan", "Tid Scan", "Tid Range Scan",
    }


def all_declared_tasks_are_coordinator_local(
    regional_document: dict[str, Any], coordinator_endpoint: str
) -> bool:
    """Recognize a fully exposed Citus task set placed on its coordinator.

    A regional Citus coordinator may own shard placements and execute a task
    locally. This is exact only when EXPLAIN exposes every declared task and
    every task endpoint resolves to the captured coordinator endpoint.
    """
    coordinator_host = endpoint_host(coordinator_endpoint)
    tasks = task_instances(regional_document.get("plan"))
    declared = declared_citus_task_count(regional_document.get("plan"))
    if not coordinator_host or not tasks or declared != len(tasks):
        return False
    return all(
        endpoint_host(first_text(task, WORKER_KEYS)) == coordinator_host
        for _ordinal, task, _path in tasks
    )


def endpoint_host(value: str) -> str:
    text = value.strip().lower()
    if not text:
        return ""
    host_match = re.search(r"(?:^|\s)host=([^\s]+)", text)
    if host_match:
        return host_match.group(1).strip("[]")
    if text.startswith("[") and "]" in text:
        return text[1 : text.index("]")]
    return text.split(":", 1)[0].split()[0]


def planned_task_hashes_by_lineage(
    regional_records: list[dict[str, Any]],
) -> dict[tuple[str, int], set[str]]:
    """Index exact Citus task SQL fingerprints for selected regional lineages."""
    result: dict[tuple[str, int], set[str]] = defaultdict(set)
    for record in regional_records:
        region = str(record.get("region") or "")
        hashes = {
            correlation_sql_hash(sql)
            for _ordinal, task, _path in task_instances(record.get("plan"))
            if (sql := first_text(task, TASK_SQL_KEYS))
        }
        for value in record.get("global_pids") or [record.get("global_pid")]:
            global_pid = optional_int(value)
            if region and global_pid is not None:
                result[(region, global_pid)].update(hashes)
    return result


def coordinator_task_documents(
    documents: list[tuple[dict[str, Any], dict[str, Any]]],
    regional_roots: list[tuple[dict[str, Any], dict[str, Any]]],
    selected_gpids: set[tuple[str, int]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Retain task backends, not nested copies from a regional root backend."""
    root_backends = {
        (str(node.get("node_id") or ""), str(document.get("pid") or ""))
        for node, document in regional_roots
    }
    result = []
    for node, document in documents:
        if node.get("node_role") not in REGIONAL_ROLES:
            continue
        if document.get("capture_role") != "task_plan":
            continue
        if (str(node.get("node_id") or ""), str(document.get("pid") or "")) in root_backends:
            continue
        global_pid = direct_citus_global_pid(document)
        if global_pid is None or (str(node.get("logical_region") or ""), global_pid) not in selected_gpids:
            continue
        require_consistent_direct_global_pid(document, node=node)
        result.append((node, document))
    return result


def worker_document_is_task_evidence(
    node: dict[str, Any],
    document: dict[str, Any],
    expected_hashes: dict[tuple[str, int], set[str]],
) -> bool:
    """Retain classified tasks and exact planned-task matches.

    The hash path covers short/reference tasks whose SQL shape has no shard suffix
    and therefore cannot always be classified as ``task_plan`` from text alone.
    """
    if document.get("capture_role") == "task_plan":
        return True
    global_pid = optional_int(document.get("global_pid"))
    if global_pid is None:
        return False
    observed_hash = str(
        document.get("correlation_text_sha256")
        or document.get("source_text_sha256")
        or ""
    )
    return bool(
        observed_hash
        and observed_hash
        in expected_hashes.get(
            (str(node.get("logical_region") or ""), global_pid), set()
        )
    )


def infer_batch_global_pid_claims(
    gac_documents: list[tuple[dict[str, Any], dict[str, Any]]],
    regional_documents: list[tuple[dict[str, Any], dict[str, Any]]],
    workers: dict[tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]],
) -> dict[tuple[str, str], int]:
    trace_tokens = {
        str(document.get("trace_id") or document.get("application_name") or "")
        for _node, document in gac_documents
        if int(document.get("nesting_level") or 0) == 0
    }
    claims: dict[tuple[str, str], int] = {}
    for trace_token in sorted(token for token in trace_tokens if token):
        roots_by_region: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for node, document in regional_documents:
            if not application_name_belongs(document, trace_token):
                continue
            if not regional_root_document(document):
                continue
            roots_by_region[str(node.get("logical_region") or "")].append(document)
        for region, roots in roots_by_region.items():
            candidate_sets = [
                set(exact_global_pid_candidates(document, region, workers))
                for document in roots
            ]
            candidate_sets = [values for values in candidate_sets if values]
            if not candidate_sets:
                continue
            shared = set.intersection(*candidate_sets)
            if len(shared) == 1:
                claims[(trace_token, region)] = next(iter(shared))
    return claims


def substantive_worker_stage(document: dict[str, Any]) -> int:
    if document.get("capture_role") != "task_plan":
        return 0
    query_text = str(document.get("plan", {}).get("Query Text") or "").lower()
    if "pg_prepared_xacts" in query_text or "dump_local_wait_edges" in query_text:
        return 0
    root = document.get("plan", {}).get("Plan")
    if not isinstance(root, dict):
        return 0
    schema = str(root.get("Schema") or "").lower()
    if schema in {"pg_catalog", "information_schema"}:
        return 0
    return 1


def has_repartition_stage(
    regional_document: dict[str, Any], internal_documents: list[dict[str, Any]]
) -> bool:
    plans = [regional_document, *internal_documents]
    return any(plan_contains_repartition(document.get("plan")) for document in plans)


def plan_contains_repartition(plan: Any) -> bool:
    if isinstance(plan, dict):
        if "Dependent Jobs" in plan:
            return True
        if str(plan.get("Tasks Shown") or "").lower().find("re-partition") >= 0:
            return True
        return any(plan_contains_repartition(value) for value in plan.values())
    if isinstance(plan, list):
        return any(plan_contains_repartition(value) for value in plan)
    return False


def regional_root_document(document: dict[str, Any]) -> bool:
    nesting_level = document.get("nesting_level")
    if int(nesting_level or 0) != 0:
        return False
    if document.get("statement_kind") == "fdw_cursor":
        return True
    query_text = str(document.get("plan", {}).get("Query Text") or "").lstrip()
    if query_text:
        if re.match(r"DECLARE\s+c\d+\s+CURSOR\s+FOR\b", query_text, re.IGNORECASE):
            return True
        # Legacy agent and unit-test documents did not expose nesting metadata.
        return nesting_level is None
    # Legacy auto_explain documents can predate retained Query Text. They remain
    # eligible for exact GAC Remote SQL hash matching in the fallback path.
    return not document.get("capture_window_id")


def _operator_shape(plan: Mapping[str, Any]) -> tuple:
    """Compare the planned local tree to its execution without runtime counters."""
    return (
        plan.get("Node Type"),
        tuple(_operator_shape(c) for c in plan.get("Plans") or [] if isinstance(c, Mapping)),
    )


def regional_stage_plans(
    documents: list[dict[str, Any]],
    node: dict[str, Any],
    clock_alignment: dict[str, Any],
    *,
    outer_plan: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Select Citus subplans run before the outer operator starts.

    A level-one SQL call inside an operator (e.g. PL/pgSQL via SPI) also
    produces a task_plan event. Its buffer usage is already included in the
    caller. Citus 14 ExecutePlanIntoDestReceiver opens an unnamed portal
    with empty SQL. Check that evidence even with query text suppressed,
    and match the plan against an actual declaration in the outer tree.
    Raw nested events remain in the capture.
    """
    declared = distributed_subplans(plan_root(outer_plan) or {})
    if not declared:
        return []
    shapes = Counter(
        _operator_shape(planned)
        for subplan in declared
        if (planned := plan_root(subplan.get("PlannedStmt"))) is not None
    )
    empty_sql = correlation_sql_hash("")
    stages = []
    for document in documents:
        if document.get("capture_role") != "task_plan":
            continue
        if int(document.get("nesting_level") or 0) != 1:
            continue
        plan = document.get("plan")
        if not isinstance(plan, dict):
            continue
        source_hash = document.get("source_text_sha256")
        if plan.get("Query Text") or (source_hash and source_hash != empty_sql):
            continue
        if not source_hash and plan.get("Query Text") != "":
            continue
        root = plan_root(plan)
        if root is None:
            continue
        shape = _operator_shape(root)
        if not shapes[shape]:
            continue
        shapes[shape] -= 1
        stages.append(
            {
                "capture_role": "citus_stage_plan",
                "nesting_level": 1,
                "query_id": str(document.get("query_id") or "unknown"),
                "plan": plan,
                **timing_fields(document, node, clock_alignment),
            }
        )
    return stages


def timing_fields(
    document: dict[str, Any],
    node: dict[str, Any],
    clock_alignment: dict[str, Any],
) -> dict[str, Any]:
    node_id = str(node.get("node_id") or "")
    alignment = clock_alignment.get(node_id)
    started = optional_float(document.get("started_at_unix"))
    finished = optional_float(document.get("completed_at_unix"))
    interval = interval_alignment(started, finished, alignment)
    start_alignment = interval.get("start")
    finish_alignment = interval.get("finish")
    return {
        "started_at_unix": started,
        "finished_at_unix": finished,
        "normalized_started_at_unix": (
            start_alignment.get("normalized_at_unix")
            if isinstance(start_alignment, dict)
            else None
        ),
        "normalized_finished_at_unix": (
            finish_alignment.get("normalized_at_unix")
            if isinstance(finish_alignment, dict)
            else None
        ),
        "clock_alignment": interval,
        "duration_ms": document.get("duration_ms"),
        "timing_source": document.get("timing_source"),
    }


def topology_from_nodes(node_payloads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    nodes = [payload["node"] for payload in node_payloads.values()]
    return {
        "source": "distributed_node_agent_identity",
        "nodes": sorted(nodes, key=lambda item: str(item.get("node_id") or "")),
        "citus_catalogs": {
            node_id: payload.get("postgres_metadata", {}).get("citus_topology")
            for node_id, payload in sorted(node_payloads.items())
            if isinstance(payload.get("postgres_metadata"), dict)
            and payload.get("postgres_metadata", {}).get("citus_topology")
        },
    }


def application_belongs(document: dict[str, Any], trace_token: str) -> bool:
    trace_id = str(document.get("trace_id") or "")
    application = str(document.get("application_name") or "")
    return trace_identity_matches(trace_id, trace_token) or trace_identity_matches(
        application, trace_token
    )


def capture_window_belongs(document: dict[str, Any], capture_token: str) -> bool:
    """Capture membership selects candidates; it never proves query identity."""
    return str(document.get("capture_window_id") or "") == capture_token


def application_name_belongs(document: dict[str, Any], trace_token: str) -> bool:
    application = str(document.get("application_name") or "")
    return trace_identity_matches(application, trace_token)


def backend_lineage_id_for(
    node: dict[str, Any], document: dict[str, Any]
) -> str | None:
    backend_started_at = optional_float(document.get("backend_started_at_unix"))
    backend_pid = optional_int(document.get("pid"))
    database_oid = optional_int(document.get("database_oid"))
    node_id = str(node.get("node_id") or "")
    if not node_id or backend_started_at is None or backend_pid is None:
        return None
    database_component = str(database_oid) if database_oid is not None else "unknown-db"
    return (
        f"{node_id}:{database_component}:{backend_pid}:"
        f"{backend_started_at:.6f}"
    )


def regional_document_belongs(
    document: dict[str, Any], expected_remote_sql_hashes: set[str]
) -> bool:
    """Require exact SQL identity; window or application membership is not enough."""
    candidate_hashes = {
        str(value)
        for value in (
            document.get("correlation_text_sha256"),
            document.get("source_text_sha256"),
        )
        if value
    }
    query_text = str(document.get("plan", {}).get("Query Text") or "")
    if query_text:
        candidate_hashes.add(
            correlation_sql_hash(remote_sql_from_cursor_query(query_text))
        )
    return bool(candidate_hashes & expected_remote_sql_hashes)


def captured_logical_regions(
    node_payloads: dict[str, dict[str, Any]],
) -> frozenset[str]:
    """Return non-global region identities declared by captured database nodes."""
    regions = {
        str(payload.get("node", {}).get("logical_region") or "").strip().lower()
        for payload in node_payloads.values()
        if str(payload.get("node", {}).get("node_role") or "")
        in REGIONAL_ROLES | WORKER_ROLES
    }
    return frozenset(region for region in regions if region and region != "global")


def gac_remote_sql_by_region_and_hash(
    plan: Any, logical_regions: frozenset[str], branch_regions: dict[str, str] | None = None,
) -> dict[tuple[str, str], str]:
    """Index every GAC FDW invocation without collapsing branches by region."""
    candidates: dict[tuple[str, str], set[str]] = defaultdict(set)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            remote_sql = value.get("Remote SQL") or value.get("remote_sql")
            if isinstance(remote_sql, str) and remote_sql:
                remote_hash = correlation_sql_hash(remote_sql)
                region = gac_fdw_region(value, logical_regions, branch_regions)
                if region:
                    candidates[(region, remote_hash)].add(remote_sql)
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(plan)
    return {
        key: next(iter(statements))
        for key, statements in candidates.items()
        if len(statements) == 1
    }


def gac_fdw_invocation_counts(
    plan: Any,
    logical_regions: frozenset[str],
    branch_regions: dict[str, str] | None = None,
) -> Counter[tuple[str, str, int | None]]:
    """Count concrete Foreign Scan invocations without grouping them by region."""
    invocations: Counter[tuple[str, str, int | None]] = Counter()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            remote_sql = value.get("Remote SQL") or value.get("remote_sql")
            if isinstance(remote_sql, str) and remote_sql:
                region = gac_fdw_region(value, logical_regions, branch_regions)
                if region:
                    invocations[
                        (
                            region,
                            correlation_sql_hash(remote_sql),
                            optional_int(value.get("Citracer Cursor Number")),
                        )
                    ] += 1
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(plan)
    return invocations


def gac_fdw_region(
    operator: dict[str, Any], logical_regions: frozenset[str],
    branch_regions: dict[str, str] | None = None,
) -> str:
    """Map one FDW operator to exactly one region present in the capture topology."""
    branch_id = str(operator.get("Citracer Branch ID") or "")
    if branch_regions is not None and branch_id in branch_regions:
        region = branch_regions[branch_id]
        return region if region in logical_regions else ""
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


def regional_internal_documents(
    root_node: dict[str, Any],
    root_document: dict[str, Any],
    documents: list[tuple[dict[str, Any], dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Return only nested executor events descended from one regional cursor."""
    node_id = str(root_node.get("node_id") or "")
    backend_pid = str(root_document.get("pid") or "")
    backend_started_at = optional_float(
        root_document.get("backend_started_at_unix")
    )
    related = [
        document
        for node, document in documents
        if str(node.get("node_id") or "") == node_id
        and str(document.get("pid") or "") == backend_pid
        and (
            backend_started_at is None
            or optional_float(document.get("backend_started_at_unix"))
            == backend_started_at
        )
    ]
    nested = [
        document
        for document in related
        if int(document.get("nesting_level") or 0) > 0
    ]
    root_sequence = optional_int(root_document.get("backend_statement_sequence"))
    if root_sequence is not None:
        parent_by_sequence = {
            sequence: optional_int(document.get("parent_backend_statement_sequence"))
            for document in nested
            if (sequence := optional_int(document.get("backend_statement_sequence")))
            is not None
        }

        def descends_from_root(document: dict[str, Any]) -> bool:
            parent = optional_int(document.get("parent_backend_statement_sequence"))
            visited: set[int] = set()
            while parent is not None and parent not in visited:
                if parent == root_sequence:
                    return True
                visited.add(parent)
                parent = parent_by_sequence.get(parent)
            return False

        return [document for document in nested if descends_from_root(document)]

    roots = [document for document in related if regional_root_document(document)]
    return nested if len(roots) == 1 else []


def remote_sql_from_cursor_query(query_text: str) -> str:
    match = re.match(
        r"^\s*DECLARE\s+\S+\s+CURSOR\s+FOR\s+(.*)\s*$",
        query_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return match.group(1).strip() if match else query_text.strip()


def fdw_cursor_number(query_text: str) -> int | None:
    match = re.match(
        r'^\s*DECLARE\s+"?c(\d+)"?\s+CURSOR\s+FOR\b',
        query_text,
        flags=re.IGNORECASE,
    )
    return int(match.group(1)) if match else None


def regional_document_invocation_identity(
    document: dict[str, Any],
) -> tuple[str, int | None]:
    query_text = str(document.get("plan", {}).get("Query Text") or "")
    remote_sql = remote_sql_from_cursor_query(query_text) if query_text else ""
    source_hash = (
        correlation_sql_hash(remote_sql)
        if remote_sql
        else str(
            document.get("correlation_text_sha256")
            or document.get("source_text_sha256")
            or ""
        )
    )
    return source_hash, (
        optional_int(document.get("fdw_cursor_number"))
        or fdw_cursor_number(query_text)
    )


def optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def normalize_fdw_async_context(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    servers = []
    for item in value.get("servers") or []:
        if not isinstance(item, dict):
            continue
        options = option_map(item.get("options"))
        servers.append(
            {
                "server_name": item.get("server_name"),
                "async_capable": boolean_setting(options.get("async_capable")),
                "options": options,
            }
        )
    tables = []
    for item in value.get("foreign_tables") or []:
        if not isinstance(item, dict):
            continue
        options = option_map(item.get("options"))
        if "async_capable" in options:
            tables.append(
                {
                    "relation": item.get("relation"),
                    "server_name": item.get("server_name"),
                    "async_capable": boolean_setting(options["async_capable"]),
                }
            )
    return {
        "source": value.get("source"),
        "enable_async_append": boolean_setting(value.get("enable_async_append")),
        "servers": servers,
        "foreign_table_overrides": tables,
    }


def option_map(value: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(value, list):
        return result
    for item in value:
        key, separator, setting = str(item).partition("=")
        if separator and key:
            result[key] = setting
    return result


def boolean_setting(value: Any) -> bool | None:
    normalized = str(value).strip().lower()
    if normalized in {"on", "true", "yes", "1"}:
        return True
    if normalized in {"off", "false", "no", "0"}:
        return False
    return None


def read_activity_samples(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    samples: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"invalid PostgreSQL activity sample at {path}:{line_number}: {exc}"
            ) from exc
        if not isinstance(value, dict) or not isinstance(value.get("activities"), list):
            raise ValueError(
                f"invalid PostgreSQL activity sample at {path}:{line_number}"
            )
        samples.append(value)
    return samples


def summarize_capture_quality(
    node_payloads: dict[str, dict[str, Any]], distributed: dict[str, Any]
) -> dict[str, Any]:
    loss_nodes: list[str] = []
    invalid_event_nodes: list[str] = []
    unknown_loss_nodes: list[str] = []
    fallback_nodes: list[str] = []
    activation_failure_nodes: list[str] = []
    undrained_queue_nodes: list[str] = []
    classification_invariant_failure_nodes: list[str] = []
    for node_id, payload in node_payloads.items():
        if payload.get("plan_source") == "postgres_auto_explain":
            fallback_nodes.append(node_id)
        hook_diagnostics = [
            diagnostic
            for diagnostic in payload.get("capture_diagnostics") or []
            if diagnostic.get("artifact") == "postgres-hook-events.json"
        ]
        if payload.get("plan_source") == "postgres_executor_hook" and (
            not hook_diagnostics
            or any(
                not hook_loss_counts_known(item.get("queue_status_delta"))
                for item in hook_diagnostics
            )
        ):
            unknown_loss_nodes.append(node_id)
        for diagnostic in payload.get("capture_diagnostics") or []:
            classification = diagnostic.get("event_classification")
            if isinstance(classification, dict) and not classification.get(
                "invariant_satisfied", False
            ):
                classification_invariant_failure_nodes.append(node_id)
            delta = diagnostic.get("queue_status_delta")
            if isinstance(delta, dict) and delta.get("loss_observed"):
                loss_nodes.append(node_id)
            activation = diagnostic.get("activation")
            activation_stop = (
                activation.get("stop") if isinstance(activation, dict) else None
            )
            if isinstance(activation_stop, dict) and (
                activation_stop.get("status") == "stop_failed"
            ):
                activation_failure_nodes.append(node_id)
            drain = diagnostic.get("queue_drain_status")
            if isinstance(drain, dict) and int(drain.get("depth") or 0) > 0:
                undrained_queue_nodes.append(node_id)
            if int(diagnostic.get("invalid_event_count") or 0) > 0:
                invalid_event_nodes.append(node_id)
    failures = distributed.get("failures")
    failed_nodes = sorted(failures) if isinstance(failures, dict) else []
    return {
        "status": (
            "complete"
            if not loss_nodes
            and not invalid_event_nodes
            and not unknown_loss_nodes
            and not fallback_nodes
            and not activation_failure_nodes
            and not undrained_queue_nodes
            and not classification_invariant_failure_nodes
            and not failed_nodes
            else "partial"
        ),
        "hook_loss_nodes": sorted(set(loss_nodes)),
        "hook_loss_unknown_nodes": sorted(set(unknown_loss_nodes)),
        "invalid_event_nodes": sorted(set(invalid_event_nodes)),
        "auto_explain_fallback_nodes": sorted(set(fallback_nodes)),
        "capture_window_stop_failure_nodes": sorted(
            set(activation_failure_nodes)
        ),
        "undrained_hook_queue_nodes": sorted(set(undrained_queue_nodes)),
        "classification_invariant_failure_nodes": sorted(
            set(classification_invariant_failure_nodes)
        ),
        "collection_failure_nodes": failed_nodes,
        "requested_node_count": distributed.get("requested_node_count"),
        "collected_node_count": distributed.get("collected_node_count"),
    }


def sampled_global_pids_for_document(
    samples: list[dict[str, Any]],
    document: dict[str, Any],
    trace_token: str | None,
) -> set[int]:
    document_pid = optional_int(document.get("pid"))
    result: set[int] = set()
    for sample in samples:
        if not sample_overlaps_document(sample, document):
            continue
        for activity in sample.get("activities") or []:
            if not isinstance(activity, dict):
                continue
            if document_pid is not None and optional_int(activity.get("pid")) != document_pid:
                continue
            if trace_token is not None and not application_name_belongs(
                activity, trace_token
            ):
                continue
            global_pid = optional_int(activity.get("global_pid"))
            if global_pid is not None and global_pid > 0:
                result.add(global_pid)
    return result


def direct_citus_global_pid(document: dict[str, Any]) -> int | None:
    """Return collector-observed Citus backend identity when schema 7 provides it."""
    value = optional_int(document.get("citus_backend_global_pid"))
    return value if value is not None and value > 0 else None


def require_consistent_direct_global_pid(
    document: dict[str, Any], *, node: dict[str, Any]
) -> None:
    """Fail closed when two direct identity sources contradict each other."""
    if document.get("global_pid_consistent") is not False:
        return
    raise ValueError(
        "collector observed conflicting Citus global PID identities: "
        f"node={node.get('node_id')}, backend_pid={document.get('pid')}, "
        f"application_global_pid={document.get('global_pid')}, "
        f"backend_global_pid={document.get('citus_backend_global_pid')}"
    )


def activity_interval_for_document(
    samples: list[dict[str, Any]],
    document: dict[str, Any],
    *,
    global_pid: int | None,
    source: str = "pg_stat_activity",
) -> dict[str, Any] | None:
    document_pid = optional_int(document.get("pid"))
    application_name = str(document.get("application_name") or "")
    present_indexes: list[int] = []
    starts: list[float] = []
    state_counts: dict[str, int] = defaultdict(int)
    wait_counts: dict[tuple[str, str], int] = defaultdict(int)
    blocking_pids: set[int] = set()
    leader_pids: set[int] = set()
    backend_types: set[str] = set()
    active_without_instrumented_wait = 0
    for sample_index, sample in enumerate(samples):
        if not sample_overlaps_document(sample, document):
            continue
        matched = False
        for activity in sample.get("activities") or []:
            if not isinstance(activity, dict):
                continue
            if document_pid is not None and optional_int(activity.get("pid")) != document_pid:
                continue
            activity_global_pid = optional_int(activity.get("global_pid"))
            if global_pid is not None and activity_global_pid not in {None, global_pid}:
                continue
            activity_application = str(activity.get("application_name") or "")
            if application_name and activity_application != application_name:
                continue
            matched = True
            state_counts[str(activity.get("state") or "unknown")] += 1
            wait_type = str(activity.get("wait_event_type") or "")
            wait_event = str(activity.get("wait_event") or "")
            if wait_type or wait_event:
                wait_counts[(wait_type or "unknown", wait_event or "unknown")] += 1
            elif str(activity.get("state") or "") == "active":
                active_without_instrumented_wait += 1
            blocking_pids.update(
                value
                for item in activity.get("blocking_pids") or []
                if (value := optional_int(item)) is not None
            )
            leader_pid = optional_int(activity.get("leader_pid"))
            if leader_pid is not None:
                leader_pids.add(leader_pid)
            backend_type = str(activity.get("backend_type") or "")
            if backend_type:
                backend_types.add(backend_type)
            query_started = optional_float(activity.get("query_started_at_unix"))
            if query_started is not None:
                starts.append(query_started)
        if matched:
            present_indexes.append(sample_index)
    if not present_indexes:
        return None
    first_index = present_indexes[0]
    last_index = present_indexes[-1]
    next_absent = None
    for candidate_index in range(last_index + 1, len(samples)):
        candidate_time = optional_float(samples[candidate_index].get("sampled_at_unix"))
        if candidate_time is not None:
            next_absent = candidate_time
            break
    return {
        "query_started_at_unix": min(starts) if starts else None,
        "first_seen_at_unix": optional_float(samples[first_index].get("sampled_at_unix")),
        "last_seen_at_unix": optional_float(samples[last_index].get("sampled_at_unix")),
        "next_absent_at_unix": next_absent,
        "sample_count": len(present_indexes),
        "source": source,
        "activity_profile": {
            "state_sample_counts": dict(sorted(state_counts.items())),
            "wait_sample_counts": [
                {
                    "wait_event_type": wait_type,
                    "wait_event": wait_event,
                    "sample_count": count,
                }
                for (wait_type, wait_event), count in sorted(wait_counts.items())
            ],
            "active_without_instrumented_wait_sample_count": (
                active_without_instrumented_wait
            ),
            "blocking_pids": sorted(blocking_pids),
            "leader_pids": sorted(leader_pids),
            "backend_types": sorted(backend_types),
            "interpretation": (
                "An active sample without a wait event means no instrumented wait was "
                "observed; it is not attributed to CPU."
            ),
        },
    }


def sample_overlaps_document(
    sample: dict[str, Any], document: dict[str, Any]
) -> bool:
    """Limit reusable backend samples to the completed statement interval."""
    sampled_at = optional_float(sample.get("sampled_at_unix"))
    started_at = optional_float(document.get("started_at_unix"))
    completed_at = optional_float(document.get("completed_at_unix"))
    if sampled_at is None:
        return True
    if started_at is not None and sampled_at < started_at:
        return False
    if completed_at is not None and sampled_at > completed_at:
        return False
    return True


def optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain one JSON object")
    return value
