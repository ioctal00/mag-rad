from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.analysis.boundary_accounting import summarize_boundary_records
from citracer.analysis.measurement_contract import (
    measurement_value,
    with_measurement_definition,
)
from citracer.core.model import digest, json_value
from citracer.core.plan_rows import plan_row_measurement
from citracer.core.sql import sql_hash
from citracer.reconstruction.plans import distributed_subplans, plan_root


def build_coordinator_ledger(
    document: Mapping[str, Any], boundary_ledger: Mapping[str, Any]
) -> dict[str, Any]:
    graph = mapping(document.get("operator_execution_graph"))
    nodes = {
        str(node.get("id")): node
        for node in graph.get("nodes", [])
        if isinstance(node, Mapping) and node.get("id")
    }
    canonical = mapping(document.get("canonical_trace"))
    plan_scope = mapping(canonical.get("plan_scope_index"))
    plans = [item for item in plan_scope.get("plans", []) if isinstance(item, Mapping)]
    operator_identities = [
        item
        for item in plan_scope.get("operator_identities", [])
        if isinstance(item, Mapping)
    ]
    records = [
        item
        for item in boundary_ledger.get("records", [])
        if isinstance(item, Mapping)
    ]

    operator_ids_by_plan: dict[str, list[str]] = defaultdict(list)
    for item in operator_identities:
        pid = str(item.get("plan_id") or "")
        oid = str(item.get("operator_id") or "")
        if pid and oid:
            operator_ids_by_plan[pid].append(oid)

    gac_plans = [item for item in plans if item.get("owner_relation") == "gac_plan"]
    regional_plans = [
        item for item in plans if item.get("owner_relation") == "regional_plan"
    ]
    # Citus internal stage plans (distributed subplans, repartition and
    # intermediate-result materialization) are owned by the regional execution.
    # Reconstruction already retains one observation per canonical stage.
    internal_stages_by_exec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for plan in plans:
        if plan.get("owner_relation") != "citus_internal_stage_plan":
            continue
        internal_stages_by_exec[str(plan.get("owner_node_id") or "")].append(
            plan_summary(
                plan,
                operator_identities,
                nodes,
                operator_ids_by_plan=operator_ids_by_plan,
            )
        )
    gac_inputs = [item for item in records if item.get("boundary_kind") == "region_to_gac"]
    gac_plan_summaries = plan_summaries(
        gac_plans, operator_identities, nodes, operator_ids_by_plan=operator_ids_by_plan
    )
    outcomes = mapping(mapping(document.get("canonical_snapshot")).get("results"))
    outcome_values = mapping(outcomes.get("outcomes"))
    gac = {
        "role": "gac",
        "plan_count": len(gac_plans),
        "plans": gac_plan_summaries,
        "statement_elapsed_ms": observed_scalar(
            numeric_property(
                outcome_values,
                "duration_ms",
                "gac_plan_runtime_ms",
                "execution_time_ms",
            ),
            "milliseconds",
            "canonical_snapshot.results.outcomes",
        ),
        "incoming_region_boundaries": summarize_boundary_records(gac_inputs),
        "fdw_branch_count": len(gac_inputs),
        "root_inclusive_time_distribution_ms": plan_measurement_distribution(
            gac_plan_summaries.values(), "root_inclusive_time_ms", "milliseconds"
        ),
        "root_output_rows": sum_plan_measurements(
            gac_plan_summaries.values(), "root_output_rows", "rows"
        ),
        "statement_root_resources": summarize_plan_resources(
            gac_plan_summaries.values()
        ),
        "operator_evidence": summarize_operator_evidence(
            gac_plan_summaries.values()
        ),
    }

    inputs_by_exec: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    outputs_by_exec: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    branch_paths_by_exec: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    outputs_by_region: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in records:
        bkind = item.get("boundary_kind")
        exec_id = item.get("coordinator_execution_id")
        if bkind in {"worker_to_region", "coordinator_local_task"} and exec_id:
            inputs_by_exec[str(exec_id)].append(item)
        elif bkind == "region_to_gac":
            outputs_by_region[str(item.get("region") or "unknown")].append(item)
            if exec_id:
                outputs_by_exec[str(exec_id)].append(item)
                branch_paths_by_exec[str(exec_id)].append(item)
            else:
                for member_exec_id in item.get("coordinator_execution_ids") or ():
                    if member_exec_id:
                        branch_paths_by_exec[str(member_exec_id)].append(item)

    task_owners = {
        str(edge.get("target")): str(edge.get("source"))
        for edge in graph.get("edges", [])
        if edge.get("relation") == "coordinator_task_execution"
    }
    task_accounts = {}
    for plan in plans:
        if plan.get("owner_relation") != "coordinator_task_plan":
            continue
        execution_id = str(plan.get("owner_node_id") or "")
        attrs = mapping(mapping(nodes.get(execution_id)).get("attributes"))
        summary = plan_summary(
            plan,
            operator_identities,
            nodes,
            operator_ids_by_plan=operator_ids_by_plan,
        )
        task_accounts[execution_id] = {
            "role": "regional_coordinator_task",
            "execution_id": execution_id,
            "regional_execution_id": task_owners.get(execution_id),
            "ownership_status": "unique" if execution_id in task_owners else "unresolved",
            "identity": {key: attrs.get(key) for key in (
                "region", "global_pid", "coordinator_host", "coordinator_pid",
                "backend_lineage_id", "backend_statement_sequence",
                "parent_backend_statement_sequence",
            )},
            "plan": summary,
            "statement_elapsed_ms": observed_scalar(
                attrs.get("duration_ms"), "milliseconds", "coordinator_task_execution.duration_ms"
            ),
            "statement_root_resources": summarize_plan_resources([summary]),
            "operator_evidence": summarize_operator_evidence([summary]),
        }
    local_tasks_by_exec: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    local_fingerprints: dict[str, Counter] = defaultdict(Counter)
    for task in task_accounts.values():
        owner = task.get("regional_execution_id")
        if owner:
            local_tasks_by_exec[str(owner)].append(mapping(task.get("plan")))
            attrs = mapping(mapping(nodes.get(task["execution_id"])).get("attributes"))
            key = attrs.get("correlation_text_sha256") or attrs.get("source_text_sha256")
            local_fingerprints[str(owner)][key] += 1

    regional: dict[str, Any] = {}
    by_region_inputs: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    by_region_entries: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    by_region_internal: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    by_region_local: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    regional_execution_regions: dict[str, str] = {}
    for plan in sorted(regional_plans, key=lambda item: str(item.get("owner_node_id"))):
        execution_id = str(plan.get("owner_node_id") or "")
        execution = mapping(mapping(nodes.get(execution_id)).get("attributes"))
        region = str(execution.get("region") or "unknown")
        inputs = inputs_by_exec.get(execution_id, [])
        outputs = outputs_by_exec.get(execution_id, [])
        regional_plan_summary = plan_summary(
            plan,
            operator_identities,
            nodes,
            operator_ids_by_plan=operator_ids_by_plan,
        )
        comparison = regional_statement_comparison_contract(
            region=region,
            source_sql_hash=sql_hash(execution.get("source_remote_sql")),
            plan=regional_plan_summary,
            gac_branch_paths=regional_gac_branch_paths(
                branch_paths_by_exec.get(execution_id, [])
            ),
        )
        entry = {
            "role": "regional_coordinator",
            "execution_id": execution_id,
            "identity": {
                "region": region,
                "global_pid": execution.get("global_pid"),
                "coordinator_pid": execution.get("coordinator_pid"),
                "regional_statement_instance_id": execution.get(
                    "regional_statement_instance_id"
                ),
            },
            **comparison,
            "statement_elapsed_ms": observed_scalar(
                execution.get("duration_ms"), "milliseconds", "regional_execution.duration_ms"
            ),
            "planned_task_count": integer_or_none(execution.get("planned_task_count")),
            "observed_task_boundary_count": len(inputs),
            "plan": regional_plan_summary,
            "statement_root_resources": summarize_plan_resources(
                [regional_plan_summary]
            ),
            "internal_stage_plans": internal_stages_by_exec.get(execution_id, []),
            "coordinator_plan_root_resources": coordinator_plan_root_resources(
                [regional_plan_summary],
                internal_stages_by_exec.get(execution_id, []),
                local_tasks_by_exec.get(execution_id, []),
                missing_local_task_count=missing_local_tasks(
                    inputs, nodes, local_fingerprints[execution_id]
                ),
            ),
            "operator_evidence": summarize_operator_evidence(
                [regional_plan_summary]
            ),
            "incoming_task_boundaries": summarize_boundary_records(inputs),
            "outgoing_gac_boundaries": summarize_boundary_records(outputs),
        }
        regional[execution_id] = entry
        regional_execution_regions[execution_id] = region
        by_region_inputs[region].extend(inputs)
        by_region_entries[region].append(entry)
        by_region_internal[region].extend(internal_stages_by_exec.get(execution_id, []))

    for task in task_accounts.values():
        owner = str(task.get("regional_execution_id") or "")
        region = regional_execution_regions.get(owner) or str(
            mapping(task.get("identity")).get("region") or "unknown"
        )
        by_region_local[region].append(mapping(task.get("plan")))
    for execution_id, stages in internal_stages_by_exec.items():
        if execution_id in regional_execution_regions:
            continue
        attrs = mapping(mapping(nodes.get(execution_id)).get("attributes"))
        by_region_internal[str(attrs.get("region") or "unknown")].extend(stages)

    return {
        "aggregation": "statement_roots_and_nonduplicated_typed_boundaries",
        "gac": gac,
        "regional": regional,
        "coordinator_tasks": task_accounts,
        "by_region": {
            region: region_summary(
                by_region_entries.get(region, []),
                by_region_inputs[region],
                outputs_by_region[region],
                internal_stage_plans=by_region_internal.get(region, []),
                local_task_plans=by_region_local.get(region, []),
            )
            for region in sorted(
                set(by_region_entries) | set(by_region_internal) | set(by_region_local)
            )
        },
        "semantics": {
            "coordinator_tasks": (
                "Task plans retain individual local resources and backend identities. "
                "They are not added to FDW boundary rows or regional elapsed time."
            ),
            "coordinator_temp": (
                "statement_root_resources keeps the outer regional plan roots only. "
                "coordinator_plan_root_resources adds declared Citus preparation "
                "stages and tasks in separate coordinator processes to the outer "
                "roots. An SQL call inside an active operator is already included. "
                "Missing stages or unverified task processes make the sum partial."
            ),
            "time": (
                "Plan times are retained only at each statement root. Inclusive child "
                "operator times are never summed into coordinator work."
            ),
            "regional_identity": (
                "Multiple statements in one region remain separate coordinator accounts; "
                "the region rollup does not merge their plan trees."
            ),
            "flow": (
                "Coordinator inputs and outputs are filtered from the typed boundary "
                "records by canonical regional execution identity."
            ),
        },
    }


def regional_statement_comparison_contract(
    *,
    region: str,
    source_sql_hash: str,
    plan: Mapping[str, Any],
    gac_branch_paths: list[Any],
) -> dict[str, Any]:
    semantic = {
        "role": "regional_coordinator",
        "region": region,
        "source_sql_hash": source_sql_hash or None,
    }
    exact = {
        **semantic,
        "gac_branch_paths": json_value(gac_branch_paths),
        "root_operator_type": plan.get("root_operator_type"),
        "operator_type_counts": json_value(plan.get("operator_type_counts")),
    }
    rollup = {"role": "regional_coordinator", "region": region}
    mechanism = {"role": "regional_coordinator"}
    identities = {
        "exact_entity": exact,
        "semantic_scope": semantic,
        "rollup_scope": rollup,
        "mechanism_only": mechanism,
    }
    return {
        "comparison_keys": {
            level: f"coordinator-{level}:{digest(identity)}"
            for level, identity in identities.items()
        },
        "comparison_identities": json_value(identities),
        "comparison_levels": list(identities),
    }


def regional_gac_branch_paths(outputs: list[Mapping[str, Any]]) -> list[Any]:
    paths = [
        json_value(mapping(record.get("target")).get("gac_plan_path") or [])
        for record in outputs
    ]
    return sorted(paths, key=lambda value: str(value))


def plan_summaries(
    plans: list[Mapping[str, Any]],
    operator_identities: list[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    *,
    operator_ids_by_plan: Mapping[str, list[str]] | None = None,
) -> dict[str, Any]:
    return {
        str(plan.get("plan_id")): plan_summary(
            plan,
            operator_identities,
            nodes,
            operator_ids_by_plan=operator_ids_by_plan,
        )
        for plan in plans
        if plan.get("plan_id")
    }


def plan_summary(
    plan: Mapping[str, Any],
    operator_identities: list[Mapping[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    *,
    operator_ids_by_plan: Mapping[str, list[str]] | None = None,
) -> dict[str, Any]:
    plan_id = str(plan.get("plan_id") or "")
    root_id = str(plan.get("root_operator_id") or "")
    root = mapping(nodes.get(root_id))
    properties = mapping(mapping(root.get("attributes")).get("properties"))
    if operator_ids_by_plan is not None:
        operator_ids = list(operator_ids_by_plan.get(plan_id, ()))
    else:
        operator_ids = [
            str(item.get("operator_id"))
            for item in operator_identities
            if item.get("plan_id") == plan_id
        ]
    operator_types: Counter[str] = Counter()
    declared_stages = []
    relation = plan.get("owner_relation")
    for node_id in operator_ids:
        attributes = mapping(mapping(nodes.get(node_id)).get("attributes"))
        operator = mapping(attributes.get("properties"))
        operator_types[str(operator.get("Node Type") or "Unknown")] += 1
        # Graph nodes hold a single operator. The enclosing tree is in the edges.
        if relation == "regional_plan":
            for stage in distributed_subplans(operator):
                planned = plan_root(stage.get("PlannedStmt"))
                declared_stages.append(planned.get("Node Type") if planned else None)
    rows = plan_row_measurement(properties)
    owner = mapping(nodes.get(str(plan.get("owner_node_id") or "")))
    coordinator_pid = mapping(owner.get("attributes")).get("coordinator_pid")
    scope: dict[str, Any] = {}
    if relation in {"regional_plan", "citus_internal_stage_plan", "coordinator_task_plan"}:
        scope["coordinator_pid"] = str(coordinator_pid) if coordinator_pid else None
    if relation in {"regional_plan", "citus_internal_stage_plan"}:
        scope["regional_execution_id"] = plan.get("owner_node_id")
    if relation == "regional_plan":
        scope["declared_stage_root_types"] = declared_stages
    return {
        "plan_id": plan_id,
        "root_operator_id": root_id,
        "backend_id": plan.get("backend_id"),
        **scope,
        "root_operator_type": properties.get("Node Type"),
        "operator_count": len(operator_ids),
        "operator_type_counts": dict(sorted(operator_types.items())),
        "operator_evidence": operator_evidence(operator_ids, nodes),
        "root_output_rows": (
            observed_scalar(
                rows.get("effective_rows_total"),
                "rows",
                "postgres_explain_plan_root_actual_rows",
                coverage_status=str(rows.get("availability") or "missing"),
            )
        ),
        "root_inclusive_time_ms": observed_scalar(
            properties.get("Actual Total Time"),
            "milliseconds",
            "postgres_explain_plan_root_actual_total_time",
        ),
        "root_temp_written_blocks": observed_scalar(
            properties.get("Temp Written Blocks"),
            "blocks",
            "postgres_explain_plan_root_buffers",
        ),
        "root_temp_read_blocks": observed_scalar(
            properties.get("Temp Read Blocks"),
            "blocks",
            "postgres_explain_plan_root_buffers",
        ),
    }


def region_summary(
    entries: list[Mapping[str, Any]],
    inputs: list[Mapping[str, Any]],
    outputs: list[Mapping[str, Any]],
    *,
    internal_stage_plans: list[Mapping[str, Any]] = (),
    local_task_plans: list[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    durations = sorted(
        float(value)
        for entry in entries
        if (value := mapping(entry.get("statement_elapsed_ms")).get("value")) is not None
    )
    plans = [mapping(entry.get("plan")) for entry in entries]
    return {
        "statement_count": len(entries),
        "execution_ids": sorted(str(entry.get("execution_id")) for entry in entries),
        "planned_task_count": sum(
            int(entry.get("planned_task_count") or 0) for entry in entries
        ),
        "observed_task_boundary_count": sum(
            int(entry.get("observed_task_boundary_count") or 0) for entry in entries
        ),
        "statement_elapsed_distribution_ms": (
            {
                "count": len(durations),
                "minimum": min(durations),
                "p50": statistics.median(durations),
                "maximum": max(durations),
                "unit": "milliseconds",
                "measurement_kind": "observed",
                "availability": "observed",
                "coverage_status": "complete",
                "aggregation_law": "distribution_not_sum",
                "metric_definition_id": (
                    "coordinator.regional_statement_elapsed.distribution.v1"
                ),
                "formula_version": "v1",
                "scope_semantics": "regional_coordinator_statements",
            }
            if durations
            else {"count": 0, "availability": "missing"}
        ),
        "root_inclusive_time_distribution_ms": plan_measurement_distribution(
            plans, "root_inclusive_time_ms", "milliseconds"
        ),
        "root_output_rows": sum_plan_measurements(plans, "root_output_rows", "rows"),
        "statement_root_resources": summarize_plan_resources(plans),
        "coordinator_plan_root_resources": coordinator_plan_root_resources(
            plans,
            internal_stage_plans,
            local_task_plans,
            missing_local_task_count=sum(
                entry["coordinator_plan_root_resources"]["uncaptured_local_task_plan_count"]
                for entry in entries
            ),
        ),
        "operator_evidence": summarize_operator_evidence(plans),
        "incoming_task_boundaries": summarize_boundary_records(inputs),
        "outgoing_gac_boundaries": summarize_boundary_records(outputs),
    }


COORDINATOR_ALL_ROOTS_SCOPE = (
    "regional_coordinator_outer_internal_stage_and_local_task_roots"
)
COORDINATOR_ALL_ROOTS_LAW = "sum_across_disjoint_coordinator_plan_roots"


def missing_local_tasks(records, nodes, captured: Counter) -> int:
    """An extra merge plan cannot replace a missing listed task.

    Compare within each statement before aggregating by region. Older
    boundaries without an SQL fingerprint can only be checked by count.
    """
    expected = Counter(
        mapping(mapping(nodes.get(item.get("task_id"))).get("attributes")).get("source_text_sha256")
        for item in records if item.get("boundary_kind") == "coordinator_local_task"
    )
    missing_by_count = expected.total() - captured.total()
    expected.pop(None, None)
    return max(missing_by_count, (expected - captured).total())


def coordinator_plan_root_resources(
    outer_plans: Any,
    internal_stage_plans: Any,
    local_task_plans: Any,
    *,
    missing_local_task_count: int = 0,
) -> dict[str, Any]:
    """Sum disjoint coordinator counters within a single region.

    The agent selects pre-execution stages from the declared Citus subplans.
    Canonical backend IDs of tasks and statements use different namespaces.
    Compare local PIDs as well, even when replaying an older capture.
    """
    outer = [mapping(plan) for plan in outer_plans]
    internal = [mapping(plan) for plan in internal_stage_plans]
    local = [mapping(plan) for plan in local_task_plans]
    # Archived graphs may label an arbitrary nested call as a stage. Check
    # the declaration on its own statement, even in a rollup over a region.
    # If there are extra roots of the same type, none is uniquely attributable.
    declared = Counter(
        (plan["regional_execution_id"], kind)
        for plan in outer for kind in plan["declared_stage_root_types"]
    )
    captured = Counter((p["regional_execution_id"], p["root_operator_type"]) for p in internal)
    excess = captured - declared
    verified = [
        plan for plan in internal
        if plan["root_operator_type"]
        and (plan["regional_execution_id"], plan["root_operator_type"]) not in excess
    ]
    missing_stages = declared.total() - len(verified)
    withheld_stages = len(internal) - len(verified)
    owner_backends = {
        str(plan.get("backend_id"))
        for plan in outer + internal
        if plan.get("backend_id")
    }
    owner_pids = {plan.get("coordinator_pid") for plan in outer + internal}
    separate = [
        plan
        for plan in local
        if owner_pids and None not in owner_pids
        and plan.get("coordinator_pid") and plan["coordinator_pid"] not in owner_pids
        and plan.get("backend_id") and str(plan["backend_id"]) not in owner_backends
    ]
    withheld = len(local) - len(separate)
    # A local task that ran (it has a Citus task boundary) but whose plan was not
    # captured leaves its temp writes unknown: the total is then a lower bound.
    uncaptured = missing_local_task_count
    result: dict[str, Any] = {
        "statement_count": len(outer) + len(internal) + len(local),
        "components": {
            "outer_plans": summarize_plan_resources(outer),
            "internal_stages": summarize_plan_resources(internal),
            "local_tasks": summarize_plan_resources(local),
        },
        "withheld_local_task_root_count": withheld,
        "uncaptured_local_task_plan_count": uncaptured,
        "uncaptured_internal_stage_plan_count": missing_stages,
        "withheld_internal_stage_root_count": withheld_stages,
    }
    for key, name in (
        ("root_temp_written_blocks", "temp_written_blocks"),
        ("root_temp_read_blocks", "temp_read_blocks"),
    ):
        total = sum_root_measurements(
            outer + verified + separate,
            key,
            "blocks",
            metric_definition_id=f"coordinator.all_plan_roots.{key}.sum.v1",
            scope_semantics=COORDINATOR_ALL_ROOTS_SCOPE,
            aggregation_law=COORDINATOR_ALL_ROOTS_LAW,
        )
        if (withheld or uncaptured or missing_stages or withheld_stages) and total.get("value") is not None:
            total["coverage_status"] = "partial"
            total["withheld_local_task_root_count"] = withheld
            total["uncaptured_local_task_plan_count"] = uncaptured
            total["uncaptured_internal_stage_plan_count"] = missing_stages
            total["withheld_internal_stage_root_count"] = withheld_stages
        result[name] = total
    return result


def operator_evidence(
    operator_ids: list[str], nodes: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    operators = [mapping(nodes.get(node_id)) for node_id in operator_ids]
    typed = [
        (node, mapping(mapping(node.get("attributes")).get("properties")))
        for node in operators
    ]
    sorts = [(node, props) for node, props in typed if "Sort" in node_type(props)]
    hashes = [(node, props) for node, props in typed if "Hash" in node_type(props)]
    blocking = [
        (node, props) for node, props in typed if candidate_blocking_type(props)
    ]
    sort_methods = Counter(
        str(props.get("Sort Method"))
        for _, props in sorts
        if props.get("Sort Method")
    )
    blocking_types = Counter(node_type(props) for _, props in blocking)
    hash_batches_values = [
        value
        for _, props in hashes
        if (value := numeric_property(props, "Hash Batches", "Batches")) is not None
    ]
    sort_space_values = [
        value
        for _, props in sorts
        if (value := numeric_property(props, "Sort Space Used")) is not None
    ]
    hash_memory_values = [
        value
        for _, props in hashes
        if (value := numeric_property(props, "Peak Memory Usage")) is not None
    ]
    return {
        "sort_operator_count": len(sorts),
        "external_sort_operator_count": sum(
            1 for _, props in sorts if external_sort(props)
        ),
        "sort_method_counts": dict(sorted(sort_methods.items())),
        "max_sort_space_kb": optional_observed_max(
            sort_space_values, "kilobytes", "postgres_explain_sort_space_used"
        ),
        "hash_operator_count": len(hashes),
        "multi_batch_hash_operator_count": sum(
            1
            for _, props in hashes
            if (numeric_property(props, "Hash Batches", "Batches") or 1) > 1
        ),
        "max_hash_batches": optional_observed_max(
            hash_batches_values, "count", "postgres_explain_hash_batches"
        ),
        "max_hash_memory_kb": optional_observed_max(
            hash_memory_values, "kilobytes", "postgres_explain_peak_memory_usage"
        ),
        "candidate_blocking_operator_count": len(blocking),
        "candidate_blocking_type_counts": dict(sorted(blocking_types.items())),
        "candidate_blocking_operator_ids": sorted(
            str(node.get("id")) for node, _ in blocking if node.get("id")
        ),
    }


def summarize_plan_resources(plans: Any) -> dict[str, Any]:
    plan_list = [mapping(plan) for plan in plans]
    return {
        "statement_count": len(plan_list),
        "temp_written_blocks": sum_plan_measurements(
            plan_list, "root_temp_written_blocks", "blocks"
        ),
        "temp_read_blocks": sum_plan_measurements(
            plan_list, "root_temp_read_blocks", "blocks"
        ),
        "statements_with_temp_writes": sum(
            1
            for plan in plan_list
            if (measurement_value(plan.get("root_temp_written_blocks")) or 0) > 0
        ),
    }


def summarize_operator_evidence(plans: Any) -> dict[str, Any]:
    evidence = [mapping(mapping(plan).get("operator_evidence")) for plan in plans]
    result: dict[str, Any] = {
        key: sum(int(item.get(key) or 0) for item in evidence)
        for key in (
            "sort_operator_count",
            "external_sort_operator_count",
            "hash_operator_count",
            "multi_batch_hash_operator_count",
            "candidate_blocking_operator_count",
        )
    }
    for source_key, target_key in (
        ("sort_method_counts", "sort_method_counts"),
        ("candidate_blocking_type_counts", "candidate_blocking_type_counts"),
    ):
        counts: Counter[str] = Counter()
        for item in evidence:
            counts.update(
                {
                    str(name): int(count)
                    for name, count in mapping(item.get(source_key)).items()
                }
            )
        result[target_key] = dict(sorted(counts.items()))
    result["max_sort_space_kb"] = max_plan_measurements(
        evidence, "max_sort_space_kb", "kilobytes"
    )
    result["max_hash_batches"] = max_plan_measurements(
        evidence, "max_hash_batches", "count"
    )
    result["max_hash_memory_kb"] = max_plan_measurements(
        evidence, "max_hash_memory_kb", "kilobytes"
    )
    result["candidate_blocking_operator_ids"] = sorted(
        {
            str(operator_id)
            for item in evidence
            for operator_id in item.get("candidate_blocking_operator_ids", [])
        }
    )
    return result


def plan_measurement_distribution(
    plans: Any, key: str, unit: str
) -> dict[str, Any]:
    values = sorted(
        value
        for plan in plans
        if (value := measurement_value(mapping(plan).get(key))) is not None
    )
    if not values:
        return missing_measurement(
            unit,
            "distribution_not_sum",
            metric_definition_id=f"coordinator.plan_roots.{key}.distribution.v1",
            scope_semantics="coordinator_statement_roots",
        )
    return with_measurement_definition(
        {
            "count": len(values),
            "minimum": min(values),
            "p50": statistics.median(values),
            "maximum": max(values),
            "unit": unit,
            "measurement_kind": "observed",
            "availability": "observed",
            "coverage_status": "complete",
            "aggregation_law": "distribution_not_sum",
        },
        metric_definition_id=f"coordinator.plan_roots.{key}.distribution.v1",
        scope_semantics="coordinator_statement_roots",
        aggregation_law="distribution_not_sum",
    )


def sum_plan_measurements(plans: Any, key: str, unit: str) -> dict[str, Any]:
    return sum_root_measurements(
        plans,
        key,
        unit,
        metric_definition_id=f"coordinator.plan_roots.{key}.sum.v1",
        scope_semantics="coordinator_statement_roots",
        aggregation_law="sum_across_distinct_statement_roots",
    )


def sum_root_measurements(
    plans: Any,
    key: str,
    unit: str,
    *,
    metric_definition_id: str,
    scope_semantics: str,
    aggregation_law: str,
) -> dict[str, Any]:
    plan_list = [mapping(plan) for plan in plans]
    values = [
        value
        for plan in plan_list
        if (value := measurement_value(plan.get(key))) is not None
    ]
    if not values:
        return missing_measurement(
            unit,
            aggregation_law,
            metric_definition_id=metric_definition_id,
            scope_semantics=scope_semantics,
            measurement_kind="derived",
        )
    coverage = "complete" if len(values) == len(plan_list) else "partial"
    return with_measurement_definition(
        {
            "value": float(sum(values)),
            "unit": unit,
            # This value is a scope rollup even when the scope currently has one
            # statement root. Cardinality must not change its measurement contract.
            "measurement_kind": "derived",
            "availability": "observed",
            "coverage_status": coverage,
            "aggregation_law": aggregation_law,
            "observed_statement_count": len(values),
            "statement_count": len(plan_list),
        },
        metric_definition_id=metric_definition_id,
        scope_semantics=scope_semantics,
        aggregation_law=aggregation_law,
    )


def max_plan_measurements(plans: Any, key: str, unit: str) -> dict[str, Any]:
    values = [
        value
        for plan in plans
        if (value := measurement_value(mapping(plan).get(key))) is not None
    ]
    return optional_observed_max(values, unit, "postgres_explain_operator_evidence")


def optional_observed_max(values: list[float], unit: str, source: str) -> dict[str, Any]:
    if not values:
        return missing_measurement(
            unit,
            "maximum",
            metric_definition_id=f"coordinator.{source}.maximum.v1",
            scope_semantics="coordinator_plan_operators",
        )
    return with_measurement_definition(
        {
            "value": float(max(values)),
            "unit": unit,
            "measurement_kind": "observed",
            "availability": "observed",
            "coverage_status": "complete",
            "aggregation_law": "maximum",
            "source": source,
        },
        metric_definition_id=f"coordinator.{source}.maximum.v1",
        scope_semantics="coordinator_plan_operators",
        aggregation_law="maximum",
    )


def missing_measurement(
    unit: str,
    aggregation_law: str,
    *,
    metric_definition_id: str,
    scope_semantics: str,
    measurement_kind: str = "observed",
) -> dict[str, Any]:
    return with_measurement_definition(
        {
            "value": None,
            "unit": unit,
            "measurement_kind": measurement_kind,
            "availability": "missing",
            "coverage_status": "missing",
            "aggregation_law": aggregation_law,
        },
        metric_definition_id=metric_definition_id,
        scope_semantics=scope_semantics,
        aggregation_law=aggregation_law,
    )


def node_type(properties: Mapping[str, Any]) -> str:
    return str(properties.get("Node Type") or "Unknown")


def numeric_property(properties: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = properties.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return float(value)
    return None


def external_sort(properties: Mapping[str, Any]) -> bool:
    method = str(properties.get("Sort Method") or "").lower()
    return "external" in method or "disk" in method


def candidate_blocking_type(properties: Mapping[str, Any]) -> bool:
    kind = node_type(properties)
    return any(
        token in kind for token in ("Aggregate", "Sort", "WindowAgg", "Materialize")
    )


def observed_scalar(
    value: Any,
    unit: str,
    source: str,
    *,
    coverage_status: str = "complete",
) -> dict[str, Any]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return with_measurement_definition(
            {
                "value": None,
                "unit": unit,
                "measurement_kind": "observed",
                "availability": "missing",
                "coverage_status": "missing",
            },
            metric_definition_id=f"coordinator.{source}.v1",
            scope_semantics="coordinator_statement_or_plan_root",
            aggregation_law="nonadditive",
        )
    return with_measurement_definition(
        {
            "value": float(value),
            "unit": unit,
            "measurement_kind": "observed",
            "availability": "observed",
            "coverage_status": coverage_status,
            "source": source,
        },
        metric_definition_id=f"coordinator.{source}.v1",
        scope_semantics="coordinator_statement_or_plan_root",
        aggregation_law="nonadditive",
    )


def integer_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
