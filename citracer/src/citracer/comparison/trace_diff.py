from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.analysis.metric_catalog import plan_property_names_for_view
from citracer.comparison.account_diff import build_trace_account_diff
from citracer.comparison.intervention import (
    build_structured_diff,
    compare_domains,
    compare_graphs,
    flatten_context,
    runtime_delta,
    trace_reference,
)
from citracer.comparison.transition_contract import normalize_transition_manifest
from citracer.comparison.transition_analysis import build_comparability, build_transition_analysis
from citracer.core.evidence import OutputPolicy, collection_summary
from citracer.core.model import digest, json_value
from citracer.trace.context import build_context_snapshot
from citracer.trace.document import get_operator_execution_graph, validate_trace_document

TRACE_DIFF_RESULT_SCHEMA_VERSION = "citracer-trace-diff-result-v1"


def build_trace_diff_result(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    manifest: Mapping[str, Any] | None = None,
    *,
    output_policy: OutputPolicy | None = None,
) -> dict[str, Any]:
    policy = output_policy or OutputPolicy()
    before_validation = validate_trace_document(before)
    after_validation = validate_trace_document(after)
    before_id = trace_id(before)
    after_id = trace_id(after)
    transition = normalize_transition_manifest(
        manifest,
        before_trace_ids=[before_id],
        after_trace_ids=[after_id],
    )
    result_contract = transition["result_contract"]
    runtime = runtime_delta(before, after)
    graph_diff = compare_graphs(before, after)
    domain_deltas = compare_domains(before, after)
    full_views = build_structured_diff(
        before,
        after,
        graph_diff=graph_diff,
        domain_deltas=domain_deltas,
        result_equivalence=result_contract,
        runtime=runtime,
        output_policy=OutputPolicy.for_detail_level("full"),
    )
    views = (
        full_views
        if policy.detail_level == "full"
        else compact_structured_views(full_views, policy)
    )
    alignment = build_alignment_contract(before, after, full_views)
    context = compare_context_snapshots(before, after)
    status, reasons = construction_status(before_validation, after_validation)
    result_warning = result_contract_warning(result_contract)
    all_changes = build_change_set(full_views, context, runtime)
    before_context = context_snapshot(before)
    after_context = context_snapshot(after)
    comparability = build_comparability(
        transition=transition,
        construction_status={"status": status, "limitations": reasons},
        alignment=alignment,
        before_context=before_context,
        after_context=after_context,
    )
    semantic_analysis = build_transition_analysis(
        alignment=alignment,
        context_diff=context,
        runtime=runtime,
        changes=all_changes,
    )
    account_diff = build_trace_account_diff(before, after)
    change_output = collection_summary(all_changes, policy)
    result = {
        "schema_version": TRACE_DIFF_RESULT_SCHEMA_VERSION,
        "transition_manifest": transition,
        "before": trace_reference(before, before_validation),
        "after": trace_reference(after, after_validation),
        "construction_status": {
            "status": status,
            "limitations": reasons,
            "warnings": [result_warning] if result_warning else [],
        },
        "comparability": comparability,
        "alignment": alignment,
        "context_diff": context,
        "outcome": {
            "runtime": json_value(runtime),
            "result_contract": json_value(result_contract),
        },
        "semantic_analysis": semantic_analysis,
        "account_diff": account_diff,
        "changes": change_output["items"],
        "change_count": change_output["item_count"],
        "changes_sha256": change_output["items_sha256"],
        "changes_truncated": change_output["items_truncated"],
        "views": views,
        "interpretation": {
            "causal_attribution": "not_claimed",
            "declared_action_role": (
                "optional opaque transition context; never required by the diff engine"
            ),
            "context_role": "observed or declared context, separate from execution change",
            "alignment_policy": (
                "claims are bounded by each change's alignment_level; unmatched "
                "operators are never force-paired"
            ),
            "detail_level": policy.detail_level,
        },
    }
    identity = {
        "schema_version": TRACE_DIFF_RESULT_SCHEMA_VERSION,
        "transition_manifest": transition,
        "before": result["before"],
        "after": result["after"],
        "construction_status": result["construction_status"],
        "comparability": result["comparability"],
        "alignment": alignment,
        "context_diff": context,
        "outcome": result["outcome"],
        "semantic_analysis_id": semantic_analysis["analysis_id"],
        "account_diff_id": account_diff["account_diff_id"],
        "change_count": result["change_count"],
        "changes_sha256": result["changes_sha256"],
    }
    result["diff_id"] = f"trace-diff:{digest(identity)}"
    return result


def compact_structured_views(
    full_views: Mapping[str, Any], policy: OutputPolicy
) -> dict[str, Any]:
    views = json_value(full_views)
    structural = mapping(views.get("structural"))
    alignment = mapping(structural.get("operator_alignment"))
    for name in ("matched_operators", "removed_operators", "added_operators"):
        compact_named_collection(alignment, name, policy)

    resources = mapping(views.get("resources"))
    compact_named_collection(resources, "operator_property_deltas", policy)

    placement = mapping(views.get("placement"))
    task_diff = mapping(placement.get("task_placement_diff"))
    for name in ("moved_tasks", "removed_tasks", "added_tasks"):
        compact_named_collection(task_diff, name, policy)
    return views


def compact_named_collection(
    container: Mapping[str, Any], name: str, policy: OutputPolicy
) -> None:
    if not isinstance(container, dict):
        return
    summary = collection_summary(container.get(name) or [], policy)
    container[name] = summary["items"]
    container[f"{name}_count"] = summary["item_count"]
    container[f"{name}_sha256"] = summary["items_sha256"]
    container[f"{name}_truncated"] = summary["items_truncated"]


def build_alignment_contract(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    views: Mapping[str, Any],
) -> dict[str, Any]:
    before_sql = query_hash(before)
    after_sql = query_hash(after)
    before_plan = plan_fingerprint(before)
    after_plan = plan_fingerprint(after)
    structural = mapping(views.get("structural"))
    operator_alignment = mapping(structural.get("operator_alignment"))
    summary = mapping(operator_alignment.get("summary"))
    data_flow = mapping(views.get("data_flow"))
    stage_diff = mapping(data_flow.get("distributed_stage_diff"))
    placement = mapping(views.get("placement"))
    task_diff = mapping(placement.get("task_placement_diff"))
    task_summary = mapping(task_diff.get("summary"))
    before_operator_count = int(summary.get("before_operator_count") or 0)
    after_operator_count = int(summary.get("after_operator_count") or 0)
    exact_plan = (
        before_operator_count > 0
        and after_operator_count > 0
        and before_plan == after_plan
    )
    matched_operator_count = int(summary.get("identity_exact_match_count") or 0) + int(
        summary.get("path_exact_match_count") or 0
    ) + int(
        summary.get("structural_match_count") or 0
    )
    matched_stage_count = int(stage_diff.get("matched_stage_count") or 0)
    if exact_plan:
        level = (
            "identity_exact"
            if int(summary.get("identity_exact_match_count") or 0)
            == matched_operator_count
            else "path_exact"
        )
    elif matched_operator_count:
        level = "structural"
    elif matched_stage_count:
        level = "semantic_stage"
    elif distributed_mechanism_present(before) or distributed_mechanism_present(after):
        level = "mechanism"
    else:
        level = "unmatched"
    scopes = {
        "operators": operator_scope_alignment(summary, exact_plan=exact_plan),
        "distributed_stages": stage_scope_alignment(stage_diff),
        "task_placement": task_scope_alignment(task_summary),
        "mechanisms": mechanism_scope_alignment(before, after, stage_diff, placement),
    }
    return {
        "level": level,
        "same_sql": (
            before_sql == after_sql if before_sql is not None and after_sql is not None else None
        ),
        "before_sql_hash": before_sql,
        "after_sql_hash": after_sql,
        "same_plan_fingerprint": exact_plan,
        "before_plan_fingerprint": before_plan,
        "after_plan_fingerprint": after_plan,
        "operator_summary": json_value(summary),
        "scopes": scopes,
        "levels": {
            "identity_exact": "same canonical execution entity identity",
            "path_exact": "same normalized plan structure, backend scope, and plan path",
            "structural": "unique operator match by physical structure and lineage context",
            "semantic_stage": (
                "same regional processing role matched by an exact stage key or a "
                "unique region, stage-kind, and nesting-level fallback while physical "
                "trees may differ"
            ),
            "mechanism": "only distributed mechanism and aggregate evidence are comparable",
            "unmatched": "no reliable counterpart was found",
        },
    }


def operator_scope_alignment(
    summary: Mapping[str, Any], *, exact_plan: bool
) -> dict[str, Any]:
    before_count = int(summary.get("before_operator_count") or 0)
    after_count = int(summary.get("after_operator_count") or 0)
    identity_count = int(summary.get("identity_exact_match_count") or 0)
    path_count = int(summary.get("path_exact_match_count") or 0)
    structural_count = int(summary.get("structural_match_count") or 0)
    matched = identity_count + path_count + structural_count
    if exact_plan:
        level = "identity_exact" if identity_count == matched else "path_exact"
    elif matched:
        level = "structural"
    else:
        level = "unmatched"
    return alignment_scope(
        level=level,
        before_count=before_count,
        after_count=after_count,
        matched_count=matched,
        evidence_basis=(
            "stable canonical operator identity and normalized plan fingerprint"
            if exact_plan
            else "unique physical operator signature within execution lineage"
            if matched
            else "no unique operator counterpart"
        ),
    )


def stage_scope_alignment(stage_diff: Mapping[str, Any]) -> dict[str, Any]:
    matched = int(stage_diff.get("matched_stage_count") or 0)
    removed = len(stage_diff.get("removed_stage_keys") or [])
    added = len(stage_diff.get("added_stage_keys") or [])
    before_count = matched + removed
    after_count = matched + added
    availability = str(stage_diff.get("availability") or "unavailable")
    return {
        **alignment_scope(
            level="semantic_stage" if matched else "unmatched",
            before_count=before_count,
            after_count=after_count,
            matched_count=matched,
            evidence_basis=(
                "exact stage key or unique region, stage kind, and nesting level"
                if matched
                else "no shared distributed stage role"
            ),
        ),
        "availability": availability,
    }


def task_scope_alignment(summary: Mapping[str, Any]) -> dict[str, Any]:
    before_count = int(summary.get("before_task_count") or 0)
    after_count = int(summary.get("after_task_count") or 0)
    matched = int(summary.get("matched_task_identity_count") or 0)
    return alignment_scope(
        level="identity_exact" if matched else "unmatched",
        before_count=before_count,
        after_count=after_count,
        matched_count=matched,
        evidence_basis=(
            "declared task/shard identity or normalized SQL and shard lineage"
            if matched
            else "no shared task identity"
        ),
    )


def mechanism_scope_alignment(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    stage_diff: Mapping[str, Any],
    placement: Mapping[str, Any],
) -> dict[str, Any]:
    before_present = distributed_mechanism_present(before)
    after_present = distributed_mechanism_present(after)
    boundary_changes = len(placement.get("boundary_count_deltas") or [])
    comparable = before_present or after_present or boundary_changes > 0
    return {
        "level": "mechanism" if comparable else "unmatched",
        "before_present": before_present,
        "after_present": after_present,
        "matched_stage_count": int(stage_diff.get("matched_stage_count") or 0),
        "boundary_change_count": boundary_changes,
        "evidence_basis": (
            "distributed stage summaries and typed execution boundaries"
            if comparable
            else "no distributed mechanism evidence"
        ),
    }


def alignment_scope(
    *,
    level: str,
    before_count: int,
    after_count: int,
    matched_count: int,
    evidence_basis: str,
) -> dict[str, Any]:
    denominator = max(before_count, after_count)
    return {
        "level": level,
        "before_count": before_count,
        "after_count": after_count,
        "matched_count": matched_count,
        "coverage": matched_count / denominator if denominator else None,
        "evidence_basis": evidence_basis,
    }


def compare_context_snapshots(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    left_snapshot = context_snapshot(before)
    right_snapshot = context_snapshot(after)
    left = flatten_context(
        context_content_for_comparison(left_snapshot.get("content") or {})
    )
    right = flatten_context(
        context_content_for_comparison(right_snapshot.get("content") or {})
    )
    changes = []
    for path in sorted(set(left) | set(right)):
        # citus_settings_by_scope is a convenience projection of the authoritative
        # PostgreSQL setting records. Reporting both would duplicate one change.
        if path.startswith("citus_settings_by_scope."):
            continue
        # The opaque reference is identity metadata. When hardware details change,
        # the value-level hardware_configuration paths carry the useful diff.
        if path == "environment_ref":
            continue
        if left.get(path) == right.get(path):
            continue
        if path not in left:
            kind = "added"
        elif path not in right:
            kind = "removed"
        else:
            kind = "changed"
        changes.append(
            {
                "type": "context_changed",
                "scope": "context",
                "path": path,
                "category": path.split(".", 1)[0],
                "change_kind": kind,
                "before": json_value(left.get(path)),
                "after": json_value(right.get(path)),
                "alignment_level": "path_exact",
                "measurement_kind": (
                    "declared"
                    if path.startswith("external_context.")
                    else "sampled"
                    if ".sampled_link_capacity." in path
                    else "observed"
                ),
                "interpretation": "context_value_change_only",
                "evidence_refs": [
                    value
                    for value in (
                        left_snapshot.get("context_id"),
                        right_snapshot.get("context_id"),
                    )
                    if value
                ],
            }
        )
    return {
        "before_context_id": left_snapshot.get("context_id"),
        "after_context_id": right_snapshot.get("context_id"),
        "changed": bool(changes),
        "change_count": len(changes),
        "changes": changes,
    }


def context_content_for_comparison(value: Any) -> dict[str, Any]:
    """Project captured context onto stable, configuration-bearing identities.

    Raw snapshots intentionally retain process IDs, collection timestamps and
    collector session metadata for auditability. Those values identify a sample,
    not a database configuration, so they must not turn a repeated execution into
    a context change.
    """
    content = json_value(value if isinstance(value, Mapping) else {})
    postgres = mapping(content.get("postgres_settings_by_scope"))
    if isinstance(postgres, dict):
        target_backends = postgres.get("target_backends")
        if isinstance(target_backends, Mapping):
            postgres["target_backends"] = stable_target_backend_settings(
                target_backends
            )
        node_snapshots = postgres.get("node_snapshots")
        if isinstance(node_snapshots, Mapping):
            postgres["node_snapshots"] = stable_node_setting_snapshots(
                node_snapshots
            )
    instrumentation = content.get("instrumentation")
    if isinstance(instrumentation, Mapping):
        content["instrumentation"] = {
            key: json_value(item)
            for key, item in instrumentation.items()
            if key not in {"capture_quality", "plan_source_by_node"}
        }
    return strip_volatile_context_metadata(content)


def stable_target_backend_settings(value: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        key: json_value(value.get(key))
        for key in ("availability", "reason_code")
        if value.get(key) is not None
    }
    gac = value.get("gac")
    if isinstance(gac, Mapping):
        result["gac"] = stable_backend_setting_record(gac)
    for collection_name in ("regional", "workers"):
        records = value.get(collection_name)
        if not isinstance(records, list):
            continue
        grouped: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            if not isinstance(record, Mapping):
                continue
            key = stable_backend_scope_key(record, collection_name)
            stable = stable_backend_setting_record(record)
            variants = grouped.setdefault(key, [])
            if stable not in variants:
                variants.append(stable)
        result[collection_name] = {
            key: (
                variants[0]
                if len(variants) == 1
                else {
                    "setting_variants": sorted(
                        variants, key=lambda item: digest(item)
                    )
                }
            )
            for key, variants in sorted(grouped.items())
        }
    return result


def stable_backend_scope_key(record: Mapping[str, Any], collection_name: str) -> str:
    if collection_name == "workers":
        identity = record.get("worker_host") or record.get("node_id") or "worker"
    else:
        identity = record.get("node_id") or "coordinator"
    region = record.get("region")
    return ":".join(str(part) for part in (region, identity) if part is not None)


def stable_backend_setting_record(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: json_value(record.get(key))
        for key in (
            "node_id",
            "region",
            "worker_host",
            "effective_settings",
        )
        if record.get(key) is not None
    }


def stable_node_setting_snapshots(value: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for node_id, settings in sorted(value.items(), key=lambda item: str(item[0])):
        if isinstance(settings, list):
            keyed = {}
            for record in settings:
                if not isinstance(record, Mapping):
                    continue
                name = str(record.get("name") or "")
                if not name or name == "application_name":
                    continue
                keyed[name] = {
                    key: json_value(item)
                    for key, item in record.items()
                    if key != "name"
                }
            result[str(node_id)] = keyed
        elif isinstance(settings, Mapping):
            result[str(node_id)] = {
                str(name): json_value(record)
                for name, record in settings.items()
                if str(name) != "application_name"
            }
        else:
            result[str(node_id)] = json_value(settings)
    return result


def strip_volatile_context_metadata(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): strip_volatile_context_metadata(item)
            for key, item in value.items()
            if str(key)
            not in {
                "backend_pid",
                "settings_snapshot_id",
                "sampled_at_unix",
            }
        }
    if isinstance(value, list):
        return [strip_volatile_context_metadata(item) for item in value]
    return json_value(value)


def build_change_set(
    views: Mapping[str, Any],
    context: Mapping[str, Any],
    runtime: Mapping[str, Any],
) -> list[dict[str, Any]]:
    changes = [json_value(item) for item in context.get("changes", [])]
    if runtime.get("direction") not in {None, "unchanged", "unavailable"}:
        append_change(
            changes,
            "runtime_changed",
            scope="outcome",
            alignment_level="identity_exact",
            before_ms=runtime.get("before_ms"),
            after_ms=runtime.get("after_ms"),
            log2_gain=runtime.get("log2_gain"),
            direction=runtime.get("direction"),
        )

    temporal = mapping(views.get("temporal"))
    for delta in temporal.get("deltas", []):
        if not isinstance(delta, Mapping) or not changed_numeric_delta(delta):
            continue
        if delta.get("property") == "gac_duration_ms":
            continue
        append_change(
            changes,
            "temporal_metric_changed",
            scope="temporal_execution",
            alignment_level="mechanism",
            detail=json_value(delta),
        )
    completion_chain = mapping(temporal.get("completion_chain_change"))
    if completion_chain_changed(completion_chain):
        append_change(
            changes,
            "completion_chain_selection_changed",
            scope="temporal_execution",
            alignment_level="mechanism",
            detail=json_value(completion_chain),
        )

    structural = mapping(views.get("structural"))
    alignment = mapping(structural.get("operator_alignment"))
    for item in alignment.get("added_operators", []):
        operator = mapping(item)
        append_change(
            changes,
            "operator_added",
            scope=f"operator:{operator.get('layer') or 'unknown'}",
            alignment_level="unmatched",
            evidence_refs=[operator.get("id")],
            operator=json_value(item),
        )
    for item in alignment.get("removed_operators", []):
        operator = mapping(item)
        append_change(
            changes,
            "operator_removed",
            scope=f"operator:{operator.get('layer') or 'unknown'}",
            alignment_level="unmatched",
            evidence_refs=[operator.get("id")],
            operator=json_value(item),
        )
    resource_properties = plan_property_names_for_view("resources")
    for pair in alignment.get("matched_operators", []):
        if not isinstance(pair, Mapping):
            continue
        level = (
            "identity_exact"
            if pair.get("confidence") == "identity_exact"
            else "path_exact"
            if pair.get("confidence") == "path_exact"
            else "structural"
        )
        operator = mapping(pair.get("after_operator"))
        for delta in pair.get("property_deltas", []):
            property_name = mapping(delta).get("property")
            append_change(
                changes,
                (
                    "resource_evidence_changed"
                    if property_name in resource_properties
                    else "operator_property_changed"
                ),
                scope=f"operator:{operator.get('layer') or 'unknown'}",
                alignment_level=level,
                evidence_refs=[pair.get("before_id"), pair.get("after_id")],
                before_id=pair.get("before_id"),
                after_id=pair.get("after_id"),
                operator=json_value(operator),
                property_delta=json_value(delta),
            )

    placement = mapping(views.get("placement"))
    task_diff = mapping(placement.get("task_placement_diff"))
    for item in task_diff.get("moved_tasks", []):
        moved = json_value(item)
        if isinstance(moved, dict):
            append_change(
                changes,
                "task_moved",
                scope="task_placement",
                alignment_level="identity_exact",
                evidence_refs=[moved.get("task_identity")],
                **moved,
            )
    for change_type, key in (
        ("task_added", "added_tasks"),
        ("task_removed", "removed_tasks"),
    ):
        for item in task_diff.get(key, []):
            task = mapping(item)
            append_change(
                changes,
                change_type,
                scope="task_placement",
                alignment_level="unmatched",
                evidence_refs=[task.get("task_identity")],
                task=json_value(item),
            )

    for item in placement.get("operator_placement_changes", []):
        append_change(
            changes,
            "operator_layer_distribution_changed",
            scope="operator_placement",
            alignment_level="mechanism",
            detail=json_value(item),
        )
    for item in placement.get("boundary_count_deltas", []):
        append_change(
            changes,
            "execution_boundary_count_changed",
            scope="distributed_boundary",
            alignment_level="mechanism",
            detail=json_value(item),
        )
    for item in placement.get("runtime_role_count_deltas", []):
        append_change(
            changes,
            "runtime_role_count_changed",
            scope="runtime_placement",
            alignment_level="mechanism",
            detail=json_value(item),
        )

    resources = mapping(views.get("resources"))
    append_signal_changes(changes, resources, "resource_metric_changed")

    data_flow = mapping(views.get("data_flow"))
    append_signal_changes(changes, data_flow, "dataflow_metric_changed")
    stage_diff = mapping(data_flow.get("distributed_stage_diff"))
    append_stage_changes(changes, stage_diff)
    for ordinal, change in enumerate(changes):
        change["change_id"] = f"change:{digest([ordinal, change])}"
    return changes


def append_stage_changes(
    changes: list[dict[str, Any]], stage_diff: Mapping[str, Any]
) -> None:
    for key in stage_diff.get("added_stage_keys", []):
        append_change(
            changes,
            "distributed_stage_added",
            scope="distributed_stage",
            alignment_level="mechanism",
            evidence_refs=[key],
            stage_key=key,
        )
    for key in stage_diff.get("removed_stage_keys", []):
        append_change(
            changes,
            "distributed_stage_removed",
            scope="distributed_stage",
            alignment_level="mechanism",
            evidence_refs=[key],
            stage_key=key,
        )
    for stage in stage_diff.get("matched_stages", []):
        if not isinstance(stage, Mapping):
            continue
        refs = [stage.get("before_stage_id"), stage.get("after_stage_id")]
        for delta in stage.get("stage_metric_deltas", []):
            append_numeric_change(
                changes,
                "distributed_stage_metric_changed",
                delta,
                scope="distributed_stage",
                alignment_level="semantic_stage",
                evidence_refs=refs,
                comparison_key=stage.get("comparison_key"),
                stage_alignment=stage.get("alignment"),
            )
        append_worker_pipeline_changes(
            changes,
            mapping(stage.get("worker_pipeline_diff")),
            stage_refs=refs,
        )
        append_exchange_channel_changes(
            changes,
            mapping(stage.get("exchange_channel_diff")),
            stage_refs=refs,
        )


def append_worker_pipeline_changes(
    changes: list[dict[str, Any]],
    pipeline_diff: Mapping[str, Any],
    *,
    stage_refs: list[Any],
) -> None:
    for key in pipeline_diff.get("added_pipeline_keys", []):
        append_change(
            changes,
            "worker_pipeline_added",
            scope="worker_pipeline",
            alignment_level="semantic_stage",
            evidence_refs=[*stage_refs, key],
            comparison_key=key,
        )
    for key in pipeline_diff.get("removed_pipeline_keys", []):
        append_change(
            changes,
            "worker_pipeline_removed",
            scope="worker_pipeline",
            alignment_level="semantic_stage",
            evidence_refs=[*stage_refs, key],
            comparison_key=key,
        )
    for pipeline in pipeline_diff.get("matched_pipelines", []):
        if not isinstance(pipeline, Mapping):
            continue
        refs = [
            *stage_refs,
            pipeline.get("before_pipeline_id"),
            pipeline.get("after_pipeline_id"),
        ]
        for delta in pipeline.get("metric_deltas", []):
            append_numeric_change(
                changes,
                "worker_pipeline_metric_changed",
                delta,
                scope="worker_pipeline",
                alignment_level="semantic_stage",
                evidence_refs=refs,
                comparison_key=pipeline.get("comparison_key"),
            )
        for phase_kind in pipeline.get("added_phase_kinds", []):
            append_change(
                changes,
                "worker_phase_added",
                scope="worker_phase",
                alignment_level="semantic_stage",
                evidence_refs=refs,
                comparison_key=pipeline.get("comparison_key"),
                phase_kind=phase_kind,
            )
        for phase_kind in pipeline.get("removed_phase_kinds", []):
            append_change(
                changes,
                "worker_phase_removed",
                scope="worker_phase",
                alignment_level="semantic_stage",
                evidence_refs=refs,
                comparison_key=pipeline.get("comparison_key"),
                phase_kind=phase_kind,
            )
        for phase in pipeline.get("phase_diffs", []):
            if not isinstance(phase, Mapping):
                continue
            for delta in phase.get("metric_deltas", []):
                append_numeric_change(
                    changes,
                    "worker_phase_metric_changed",
                    delta,
                    scope="worker_phase",
                    alignment_level="semantic_stage",
                    evidence_refs=refs,
                    comparison_key=pipeline.get("comparison_key"),
                    phase_kind=phase.get("phase_kind"),
                )


def append_exchange_channel_changes(
    changes: list[dict[str, Any]],
    channel_diff: Mapping[str, Any],
    *,
    stage_refs: list[Any],
) -> None:
    for key in channel_diff.get("added_channel_keys", []):
        append_change(
            changes,
            "exchange_channel_added",
            scope="partition_exchange_channel",
            alignment_level="semantic_stage",
            evidence_refs=[*stage_refs, key],
            comparison_key=key,
        )
    for key in channel_diff.get("removed_channel_keys", []):
        append_change(
            changes,
            "exchange_channel_removed",
            scope="partition_exchange_channel",
            alignment_level="semantic_stage",
            evidence_refs=[*stage_refs, key],
            comparison_key=key,
        )
    for channel in channel_diff.get("matched_channels", []):
        if not isinstance(channel, Mapping):
            continue
        refs = [
            *stage_refs,
            channel.get("before_channel_id"),
            channel.get("after_channel_id"),
        ]
        for delta in channel.get("metric_deltas", []):
            append_numeric_change(
                changes,
                "exchange_channel_metric_changed",
                delta,
                scope="partition_exchange_channel",
                alignment_level="semantic_stage",
                evidence_refs=refs,
                comparison_key=channel.get("comparison_key"),
            )


def append_signal_changes(
    changes: list[dict[str, Any]],
    view: Mapping[str, Any],
    change_type: str,
) -> None:
    for item in view.get("signal_deltas", []):
        if not isinstance(item, Mapping):
            continue
        if item.get("direction") in {None, "unchanged", "unavailable"}:
            continue
        append_change(
            changes,
            change_type,
            scope="derived_metric",
            alignment_level="mechanism",
            detail=json_value(item),
        )


def append_numeric_change(
    changes: list[dict[str, Any]],
    change_type: str,
    delta: Any,
    *,
    scope: str,
    alignment_level: str,
    evidence_refs: list[Any],
    **payload: Any,
) -> None:
    if not isinstance(delta, Mapping) or not changed_numeric_delta(delta):
        return
    append_change(
        changes,
        change_type,
        scope=scope,
        alignment_level=alignment_level,
        evidence_refs=evidence_refs,
        detail=json_value(delta),
        **payload,
    )


def append_change(
    changes: list[dict[str, Any]],
    change_type: str,
    *,
    scope: str,
    alignment_level: str,
    measurement_kind: str = "derived",
    evidence_refs: list[Any] | tuple[Any, ...] = (),
    **payload: Any,
) -> None:
    changes.append(
        {
            "type": change_type,
            "scope": scope,
            "alignment_level": alignment_level,
            "measurement_kind": measurement_kind,
            "evidence_refs": sorted(
                {str(value) for value in evidence_refs if value not in {None, ""}}
            ),
            **payload,
        }
    )


def changed_numeric_delta(delta: Mapping[str, Any]) -> bool:
    value = delta.get("delta")
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value != 0


def completion_chain_changed(value: Mapping[str, Any]) -> bool:
    return any(
        value.get(before_key) != value.get(after_key)
        for before_key, after_key in (
            ("before_status", "after_status"),
            ("before_selected_region", "after_selected_region"),
            (
                "before_selected_task_identity",
                "after_selected_task_identity",
            ),
        )
    )


def plan_fingerprint(document: Mapping[str, Any]) -> str:
    graph = get_operator_execution_graph(document)
    operators = []
    for node in graph.get("nodes", []):
        if str(node.get("kind")) not in {
            "gac_operator",
            "regional_operator",
            "worker_operator",
        }:
            continue
        attrs = mapping(node.get("attributes"))
        props = mapping(attrs.get("properties"))
        operators.append(
            {
                "kind": node.get("kind"),
                "plan_path": json_value(attrs.get("plan_path") or []),
                "node_type": props.get("Node Type"),
                "relation": normalized_relation(props.get("Relation Name")),
                "index": normalized_relation(props.get("Index Name")),
                "join_type": props.get("Join Type"),
                "parent_relationship": props.get("Parent Relationship"),
                "custom_provider": props.get("Custom Plan Provider"),
                "expressions": {
                    name: json_value(props.get(name))
                    for name in (
                        "Filter",
                        "Index Cond",
                        "Hash Cond",
                        "Merge Cond",
                        "Join Filter",
                        "Group Key",
                        "Sort Key",
                        "Output",
                        "Function Name",
                        "Remote SQL",
                    )
                    if props.get(name) is not None
                },
            }
        )
    return f"plan:{digest(sorted(operators, key=lambda item: str(item)))}"


def query_hash(document: Mapping[str, Any]) -> str | None:
    identity = mapping(mapping(document.get("execution_state")).get("query_identity"))
    value = identity.get("normalized_sql_hash")
    return str(value) if value else None


def context_snapshot(document: Mapping[str, Any]) -> Mapping[str, Any]:
    value = document.get("context_snapshot")
    return value if isinstance(value, Mapping) else build_context_snapshot(document)


def construction_status(
    before_validation: Mapping[str, Any],
    after_validation: Mapping[str, Any],
) -> tuple[str, list[str]]:
    reasons = []
    if not before_validation.get("complete"):
        reasons.append("before_trace_incomplete")
    if not after_validation.get("complete"):
        reasons.append("after_trace_incomplete")
    return ("complete" if not reasons else "partial", reasons)


def result_contract_warning(result_contract: Mapping[str, Any]) -> str | None:
    status = result_contract.get("status")
    if status == "not_equivalent":
        return "result_not_equivalent"
    if status in {"indeterminate", "not_checked"}:
        return "result_equivalence_not_verified"
    return None


def distributed_mechanism_present(document: Mapping[str, Any]) -> bool:
    view = document.get("distributed_stage_view")
    if isinstance(view, Mapping) and bool(view.get("stages")):
        return True
    return any(
        edge.get("relation")
        in {
            "fdw_dispatch",
            "dispatches_to",
            "citus_task",
            "repartition_stage_worker_execution",
        }
        for edge in get_operator_execution_graph(document).get("edges", [])
        if isinstance(edge, Mapping)
    )


def normalized_relation(value: Any) -> str:
    text = str(value or "")
    head, separator, tail = text.rpartition("_")
    return f"{head}_<shard>" if separator and tail.isdigit() else text


def trace_id(document: Mapping[str, Any]) -> str:
    return str(document.get("document_id") or document.get("trace_token") or "unknown")


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
