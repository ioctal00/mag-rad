from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.artifacts import prepare_bundle_with_artifacts
from citracer.reconstruction.canonical_trace import (
    CANONICAL_TRACE_SCHEMA_VERSION,
    build_canonical_trace,
    validate_graph_relation_contracts,
)
from citracer.trace.coverage import build_evidence_coverage
from citracer.trace.context import (
    CONTEXT_SNAPSHOT_SCHEMA_VERSION,
    build_context_snapshot,
)
from citracer.reconstruction.critical_path import build_interval_critical_path
from citracer.analysis.diagnosis import build_diagnosis_overview
from citracer.analysis.accounting import (
    EXECUTION_ACCOUNT_SCHEMA,
    build_execution_account,
)
from citracer.analysis.diagnostic_metrics import (
    DIAGNOSTIC_METRICS_SCHEMA_VERSION,
    build_diagnostic_metrics,
)
from citracer.reconstruction.distributed_stages import (
    DISTRIBUTED_STAGE_VIEW_SCHEMA_VERSION,
    build_distributed_stage_view,
)
from citracer.core.evidence import OutputPolicy
from citracer.trace.evidence_ledger import build_evidence_ledger
from citracer.reconstruction.intermediate_graph import (
    INTERMEDIATE_RESULT_GRAPH_SCHEMA_VERSION,
    build_intermediate_result_graph,
    embedded_intermediate_lifecycle,
)
from citracer.reconstruction.logical import build_logical_graph, citus_internal_stage_role
from citracer.analysis.metric_catalog import METRIC_CATALOG_VERSION
from citracer.core.model import (
    TraceContractError,
    canonical_json_cache,
    digest,
    finalize_canonical_id,
    json_value,
)
from citracer.reconstruction.physical import build_physical_graph
from citracer.analysis.plan_templates import build_plan_template_view
from citracer.analysis.regime import characterize_regime
from citracer.trace.snapshot import build_canonical_snapshot
from citracer.reconstruction.timeline import build_temporal_execution_view, complete_stage_barriers

TRACE_DOCUMENT_SCHEMA_VERSION = "citracer-trace-document-v5"


def build_trace_document(
    bundle: Mapping[str, Any],
    *,
    output_policy: OutputPolicy | None = None,
    source_bundle_ref: str | None = None,
) -> dict[str, Any]:
    with canonical_json_cache():
        return _build_trace_document_inner(
            bundle,
            output_policy=output_policy,
            source_bundle_ref=source_bundle_ref,
        )


def _build_trace_document_inner(
    bundle: Mapping[str, Any],
    *,
    output_policy: OutputPolicy | None = None,
    source_bundle_ref: str | None = None,
) -> dict[str, Any]:
    policy = output_policy or OutputPolicy()
    prepared_bundle, artifact_inventory = prepare_bundle_with_artifacts(
        bundle,
        output_policy=policy,
        source_bundle_ref=source_bundle_ref,
    )
    operator_graph = build_logical_graph(prepared_bundle)
    placement_graph = build_physical_graph(operator_graph, prepared_bundle)
    plan_templates = build_plan_template_view(operator_graph)
    distributed_stages = build_distributed_stage_view(
        operator_graph,
        prepared_bundle.get("citus_intermediate_lifecycle")
        if isinstance(prepared_bundle.get("citus_intermediate_lifecycle"), Mapping)
        else None,
    )
    intermediate_result_graph = build_intermediate_result_graph(
        operator_graph,
        distributed_stages,
        prepared_bundle.get("citus_intermediate_lifecycle")
        if isinstance(prepared_bundle.get("citus_intermediate_lifecycle"), Mapping)
        else None,
    )
    temporal = build_temporal_execution_view(
        operator_graph,
        prepared_bundle,
        intermediate_result_graph,
    )
    evidence_coverage = build_evidence_coverage(operator_graph, artifact_inventory, temporal)
    regime = characterize_regime(
        operator_graph,
        intermediate_result_graph=intermediate_result_graph,
        instrumentation=(
            prepared_bundle.get("instrumentation")
            if isinstance(prepared_bundle.get("instrumentation"), Mapping)
            else {}
        ),
        output_policy=policy,
    )
    diagnostic_metrics = build_diagnostic_metrics(
        operator_graph,
        temporal,
        prepared_bundle,
    )
    evidence_ledger = build_evidence_ledger(operator_graph)
    trace_token = str(operator_graph["trace_token"])
    document = {
        "schema_version": TRACE_DOCUMENT_SCHEMA_VERSION,
        "trace_token": trace_token,
        "source_collected_at": (
            prepared_bundle.get("collected_at") or prepared_bundle.get("collected_at_unix")
        ),
        "capture_context": {
            "instrumentation": prepared_bundle.get("instrumentation") or {},
            "correlation": prepared_bundle.get("correlation") or {},
            "capture_diagnostics": prepared_bundle.get("capture_diagnostics") or {},
            "executor_lifecycle": prepared_bundle.get("executor_lifecycle") or {},
            "settings_snapshot_id": prepared_bundle.get("settings_snapshot_id"),
            "effective_settings": prepared_bundle.get("effective_settings") or {},
            "detail_level": policy.detail_level,
            "source_bundle_ref": source_bundle_ref,
        },
        "operator_execution_graph": operator_graph,
        "runtime_placement_graph": placement_graph,
        "temporal_execution_view": temporal,
        "plan_template_view": plan_templates,
        "distributed_stage_view": distributed_stages,
        "intermediate_result_graph": intermediate_result_graph,
        "artifact_inventory": artifact_inventory,
        "evidence_ledger": evidence_ledger,
        "evidence_coverage": evidence_coverage,
        "regime_characterization": regime,
        "diagnostic_metrics": diagnostic_metrics,
    }
    document["execution_state"] = build_execution_state(document, prepared_bundle)
    document["context_snapshot"] = build_context_snapshot(document)
    document["canonical_trace"] = build_canonical_trace(
        document,
        execution_context=document["execution_state"].get("context", {}),
    )
    document["validation"] = validate_trace_document_parts(
        operator_graph,
        placement_graph,
        execution_state=document["execution_state"],
        canonical_trace=document["canonical_trace"],
        artifact_inventory=artifact_inventory,
    )
    document["canonical_snapshot"] = build_canonical_snapshot(document)
    document["execution_account"] = build_execution_account(document)
    document["diagnosis_overview"] = build_diagnosis_overview(document)
    document["document_id"] = trace_document_id(document)
    return document


def validate_trace_document(document: Mapping[str, Any]) -> dict[str, Any]:
    if document.get("schema_version") != TRACE_DOCUMENT_SCHEMA_VERSION:
        raise TraceContractError(
            f"unsupported trace document schema: {document.get('schema_version')!r}"
        )
    operator_graph = get_operator_execution_graph(document)
    placement_graph = get_runtime_placement_graph(document)
    canonical_trace = document.get("canonical_trace")
    inventory = document.get("artifact_inventory")
    if "canonical_graph" in document:
        raise TraceContractError(
            "canonical_graph is obsolete; canonical_trace is the only shared contract"
        )
    if document.get("schema_version") == TRACE_DOCUMENT_SCHEMA_VERSION:
        if (
            not isinstance(canonical_trace, Mapping)
            or not isinstance(inventory, Mapping)
            or not isinstance(document.get("execution_state"), Mapping)
            or not isinstance(document.get("canonical_snapshot"), Mapping)
            or not isinstance(document.get("evidence_ledger"), Mapping)
            or not isinstance(document.get("diagnosis_overview"), Mapping)
            or not isinstance(document.get("execution_account"), Mapping)
            or not isinstance(document.get("diagnostic_metrics"), Mapping)
            or not isinstance(document.get("intermediate_result_graph"), Mapping)
        ):
            raise TraceContractError(
                "v5 trace document must contain canonical_trace, artifact_inventory, "
                "execution_state, canonical_snapshot, evidence_ledger, diagnosis_overview, "
                "execution_account, diagnostic_metrics, and intermediate_result_graph"
            )
        if document["execution_account"].get("schema") != EXECUTION_ACCOUNT_SCHEMA:
            raise TraceContractError("v5 trace document contains unsupported execution_account")
        if (
            document["diagnostic_metrics"].get("schema_version")
            != DIAGNOSTIC_METRICS_SCHEMA_VERSION
        ):
            raise TraceContractError("v5 trace document contains unsupported diagnostic_metrics")
        if not isinstance(document.get("temporal_execution_view"), Mapping):
            raise TraceContractError("v5 trace document must contain temporal_execution_view")
        if not isinstance(document.get("plan_template_view"), Mapping):
            raise TraceContractError("v5 trace document must contain plan_template_view")
        if canonical_trace.get("schema_version") != CANONICAL_TRACE_SCHEMA_VERSION:
            raise TraceContractError(
                "v5 trace document contains an unsupported canonical_trace schema"
            )
        validate_graph_relation_contracts("operator_execution_graph", operator_graph)
        validate_graph_relation_contracts("runtime_placement_graph", placement_graph)
        validate_graph_relation_contracts(
            "intermediate_result_graph",
            document["intermediate_result_graph"],
        )
    return validate_trace_document_parts(
        operator_graph,
        placement_graph,
        execution_state=document.get("execution_state"),
        canonical_trace=(canonical_trace if isinstance(canonical_trace, Mapping) else None),
        artifact_inventory=inventory if isinstance(inventory, Mapping) else None,
    )


def trace_document_id(document: Mapping[str, Any]) -> str:
    """Identify measured execution semantics independently of output verbosity."""
    identity = {
        "schema_version": document.get("schema_version"),
        "trace_token": document.get("trace_token"),
        "source_collected_at": document.get("source_collected_at"),
        "canonical_trace": document.get("canonical_trace"),
        "temporal_execution_view": document.get("temporal_execution_view"),
        "execution_state": document.get("execution_state"),
        "canonical_snapshot_id": (
            document.get("canonical_snapshot", {}).get("snapshot_id")
            if isinstance(document.get("canonical_snapshot"), Mapping)
            else None
        ),
        "plan_template_view": document.get("plan_template_view"),
        "distributed_stage_view": document.get("distributed_stage_view"),
        "intermediate_result_graph": document.get("intermediate_result_graph"),
        "diagnosis_overview": document.get("diagnosis_overview"),
        "execution_account": document.get("execution_account"),
    }
    return f"trace-document:{digest(identity)}"


def validate_trace_document_parts(
    logical: Mapping[str, Any],
    physical: Mapping[str, Any],
    *,
    execution_state: Mapping[str, Any] | None = None,
    canonical_trace: Mapping[str, Any] | None = None,
    artifact_inventory: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    logical_nodes = {str(node["id"]) for node in logical.get("nodes", [])}
    physical_nodes = {str(node["id"]) for node in physical.get("nodes", [])}
    dangling_operator_edges = [
        str(edge.get("id"))
        for edge in logical.get("edges", [])
        if str(edge.get("source")) not in logical_nodes
        or str(edge.get("target")) not in logical_nodes
    ]
    dangling_placement_edges = [
        str(edge.get("id"))
        for edge in physical.get("edges", [])
        if str(edge.get("source")) not in physical_nodes
        or str(edge.get("target")) not in physical_nodes
    ]
    dangling_bindings = [
        binding
        for binding in physical.get("bindings", [])
        if str(binding.get("logical_node_id")) not in logical_nodes
        or str(binding.get("physical_node_id")) not in physical_nodes
    ]
    known_artifact_ids = {
        str(item.get("artifact_id")) for item in (artifact_inventory or {}).get("artifacts", [])
    }
    dangling_artifact_refs = sorted(
        {
            str(node.get("attributes", {}).get("evidence_artifact_id"))
            for node in logical.get("nodes", [])
            if node.get("attributes", {}).get("evidence_artifact_id")
            and str(node.get("attributes", {}).get("evidence_artifact_id"))
            not in known_artifact_ids
        }
    )
    coverage = logical.get("coverage", {})
    required_layers = ("gac_plan", "fdw_dispatch", "regional_plan", "actual_worker_plans")
    incomplete_layers = [
        layer
        for layer in required_layers
        if coverage.get(layer, {}).get("status") not in {"complete", "not_applicable"}
    ]
    nodes = (execution_state or {}).get("context", {}).get("postgres_nodes") or {}
    operator_shape_issues = find_operator_shape_issues(logical, physical=physical, postgres_nodes=nodes)
    plan_scope_issues = list((canonical_trace or {}).get("issues", []))
    issue_count = (
        len(logical.get("issues", []))
        + len(physical.get("issues", []))
        + len(operator_shape_issues)
        + len(plan_scope_issues)
    )
    valid = not any(
        (
            dangling_operator_edges,
            dangling_placement_edges,
            dangling_bindings,
            dangling_artifact_refs,
        )
    )
    complete = valid and not incomplete_layers and issue_count == 0
    return {
        "valid": valid,
        "complete": complete,
        "incomplete_layers": incomplete_layers,
        "issue_count": issue_count,
        "dangling_operator_edge_ids": dangling_operator_edges,
        "dangling_placement_edge_ids": dangling_placement_edges,
        "dangling_bindings": dangling_bindings,
        "dangling_artifact_refs": dangling_artifact_refs,
        "operator_shape_issues": operator_shape_issues,
        "plan_scope_issues": plan_scope_issues,
    }


def find_operator_shape_issues(
    graph: Mapping[str, Any], *, physical: Mapping[str, Any] | None = None,
    postgres_nodes: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Find impossible main-input shapes without rejecting InitPlan/SubPlan branches."""
    nodes = {str(node.get("id")): node for node in graph.get("nodes", [])}
    children: dict[str, list[Mapping[str, Any]]] = {}
    parents: dict[str, list[str]] = {}
    for edge in graph.get("edges", []):
        if edge.get("relation") != "plan_child":
            continue
        source = str(edge.get("source"))
        target = str(edge.get("target"))
        child = nodes.get(target)
        if isinstance(child, Mapping):
            children.setdefault(source, []).append(child)
            parents.setdefault(target, []).append(source)

    issues: list[dict[str, Any]] = []
    setop_sites = None
    for node_id, node in nodes.items():
        kind = str(node.get("kind") or "")
        if not kind.endswith("_operator"):
            continue
        properties = node.get("attributes", {}).get("properties", {})
        if not isinstance(properties, Mapping):
            continue
        node_type = str(properties.get("Node Type") or "")
        child_nodes = children.get(node_id, [])
        main_children = [child for child in child_nodes if not _is_auxiliary_plan(child)]
        if node_type == "SetOp":
            if setop_sites is None:
                placement = physical or {}
                machines = {
                    n["id"]: n["attributes"] for n in placement.get("nodes", [])
                    if n.get("kind") == "machine"
                }
                setop_sites = {
                    b["logical_node_id"]: machines[b["physical_node_id"]]
                    for b in placement.get("bindings", [])
                    if b.get("relation") == "executes_on" and b.get("physical_node_id") in machines
                }
            counts = _setop_child_counts(kind, postgres_nodes or {}, setop_sites.get(node_id, {}))
            description = None if len(main_children) in counts else {
                (1,): "exactly 1 main child",
                (2,): "exactly 2 main children",
                (1, 2): "1 or 2 main children",
            }[counts]
        else:
            expected = _expected_main_child_count(node_type)
            description = (
                _expected_main_child_description(node_type)
                if expected is not None and not expected(len(main_children)) else None
            )
        if description is not None:
            issues.append(
                {
                    "code": "invalid_operator_main_child_count",
                    "operator_node_id": node_id,
                    "node_type": node_type,
                    "observed_main_children": len(main_children),
                    "auxiliary_children": len(child_nodes) - len(main_children),
                    "expected": description,
                }
            )
        if len(parents.get(node_id, [])) > 1:
            issues.append(
                {
                    "code": "operator_has_multiple_plan_parents",
                    "operator_node_id": node_id,
                    "node_type": node_type,
                    "plan_parent_ids": sorted(parents[node_id]),
                }
            )
    return issues


def _is_auxiliary_plan(node: Mapping[str, Any]) -> bool:
    properties = node.get("attributes", {}).get("properties", {})
    if not isinstance(properties, Mapping):
        return False
    relationship = str(properties.get("Parent Relationship") or "").lower()
    return relationship in {"initplan", "subplan"}


def _setop_child_counts(
    kind: str, postgres_nodes: Mapping[str, Any], site: Mapping[str, Any],
) -> tuple[int, ...]:
    # PG 18 consumes two inputs directly. Earlier versions consume a combined input.
    roles = {
        "gac_operator": {"gac", "analytics", "analytics_client"},
        "regional_operator": {"coordinator", "regional"},
        "worker_operator": {"worker"},
    }.get(kind, set())
    counts = set()
    known_node = postgres_nodes.get(site.get("machine_id"))
    candidates = [known_node] if isinstance(known_node, Mapping) else postgres_nodes.values()
    for node in candidates:
        if not isinstance(node, Mapping) or node.get("node_role") not in roles:
            continue
        if site.get("region") and site["region"] != node.get("logical_region"):
            continue
        version = str((node.get("metadata") or {}).get("server_version_num") or "")
        if not version.isdecimal() or int(version) <= 0:
            return (1, 2)
        counts.add(2 if int(version) >= 180000 else 1)
    return tuple(sorted(counts)) or (1, 2)


def _expected_main_child_count(node_type: str):
    unary = {
        "Aggregate",
        "Gather",
        "Gather Merge",
        "Group",
        "Hash",
        "Incremental Sort",
        "Limit",
        "LockRows",
        "Materialize",
        "Memoize",
        "ProjectSet",
        "Sort",
        "Subquery Scan",
        "Unique",
        "WindowAgg",
    }
    binary = {"Hash Join", "Merge Join", "Nested Loop", "Recursive Union"}
    leaf = {
        "Bitmap Index Scan",
        "CTE Scan",
        "Foreign Scan",
        "Function Scan",
        "Index Only Scan",
        "Index Scan",
        "Named Tuplestore Scan",
        "Parallel Index Only Scan",
        "Parallel Index Scan",
        "Parallel Seq Scan",
        "Sample Scan",
        "Seq Scan",
        "Table Function Scan",
        "Tid Range Scan",
        "Tid Scan",
        "Values Scan",
        "WorkTable Scan",
    }
    variadic = {"Append", "Merge Append", "BitmapAnd", "BitmapOr", "Modify Table", "ModifyTable"}
    if node_type in unary:
        return lambda count: count == 1
    if node_type in binary:
        return lambda count: count == 2
    if node_type == "Bitmap Heap Scan":
        return lambda count: count == 1
    if node_type in leaf:
        return lambda count: count == 0
    if node_type in variadic:
        return lambda count: count >= 1
    if node_type == "Result":
        return lambda count: count in {0, 1}
    return None


def _expected_main_child_description(node_type: str) -> str:
    if node_type in {"Hash Join", "Merge Join", "Nested Loop", "Recursive Union"}:
        return "exactly 2 main children"
    if node_type in {
        "Append",
        "Merge Append",
        "BitmapAnd",
        "BitmapOr",
        "Modify Table",
        "ModifyTable",
    }:
        return "at least 1 main child"
    if node_type == "Result":
        return "0 or 1 main child"
    return (
        "exactly 1 main child"
        if node_type
        not in {
            "Bitmap Index Scan",
            "CTE Scan",
            "Foreign Scan",
            "Function Scan",
            "Index Only Scan",
            "Index Scan",
            "Named Tuplestore Scan",
            "Parallel Index Only Scan",
            "Parallel Index Scan",
            "Parallel Seq Scan",
            "Sample Scan",
            "Seq Scan",
            "Table Function Scan",
            "Tid Range Scan",
            "Tid Scan",
            "Values Scan",
            "WorkTable Scan",
        }
        else "no main children"
    )


def is_trace_document(value: Mapping[str, Any]) -> bool:
    return value.get("schema_version") == TRACE_DOCUMENT_SCHEMA_VERSION


def get_operator_execution_graph(document: Mapping[str, Any]) -> Mapping[str, Any]:
    graph = document.get("operator_execution_graph")
    if not isinstance(graph, Mapping):
        raise TraceContractError("trace document must contain operator_execution_graph")
    return graph


def get_runtime_placement_graph(document: Mapping[str, Any]) -> Mapping[str, Any]:
    graph = document.get("runtime_placement_graph")
    if not isinstance(graph, Mapping):
        raise TraceContractError("trace document must contain runtime_placement_graph")
    return graph


def build_execution_state(document: Mapping[str, Any], bundle: Mapping[str, Any]) -> dict[str, Any]:
    operator_graph = get_operator_execution_graph(document)
    declared_context = bundle.get("execution_context")
    if not isinstance(declared_context, Mapping):
        declared_context = {}
    query_identity = json_value(
        declared_context.get("query_identity") or bundle.get("query_identity") or {}
    )
    if not isinstance(query_identity, dict):
        query_identity = {}
    context = {
        "topology": json_value(declared_context.get("topology") or bundle.get("topology") or {}),
        "dataset": json_value(
            declared_context.get("dataset")
            or bundle.get("dataset_context")
            or bundle.get("dataset")
            or {}
        ),
        "configuration": json_value(
            declared_context.get("configuration")
            or bundle.get("configuration_context")
            or bundle.get("configuration")
            or {}
        ),
        "versions": json_value(declared_context.get("versions") or bundle.get("versions") or {}),
        "instrumentation": json_value(
            declared_context.get("instrumentation") or bundle.get("instrumentation") or {}
        ),
        "postgres_nodes": json_value(
            declared_context.get("postgres_nodes") or bundle.get("postgres_nodes") or {}
        ),
        "hardware": json_value(
            declared_context.get("hardware") or bundle.get("hardware_context") or {}
        ),
        "catalog": json_value(
            declared_context.get("catalog") or bundle.get("catalog_context") or {}
        ),
        "target_backend_settings": json_value(
            declared_context.get("target_backend_settings")
            or bundle.get("target_backend_settings")
            or {}
        ),
        "fdw_options": json_value(
            declared_context.get("fdw_options")
            or bundle.get("fdw_options")
            or {}
        ),
        "schema_fingerprints": json_value(
            declared_context.get("schema_fingerprints")
            or bundle.get("schema_fingerprints")
            or {}
        ),
        "external_context": json_value(
            declared_context.get("external_context")
            or bundle.get("external_context")
            or {}
        ),
    }
    outcomes = json_value(declared_context.get("outcomes") or bundle.get("outcomes") or {})
    if not isinstance(outcomes, dict):
        outcomes = {}
    root_time = gac_plan_runtime(operator_graph)
    if root_time is not None:
        outcomes.setdefault("gac_plan_runtime_ms", root_time)
    state = {
        "canonical_trace_ref": "canonical_trace",
        "operator_execution_graph_ref": "operator_execution_graph",
        "runtime_placement_graph_ref": "runtime_placement_graph",
        "temporal_execution_view_ref": "temporal_execution_view",
        "distributed_stage_view_ref": "distributed_stage_view",
        "intermediate_result_graph_ref": "intermediate_result_graph",
        "query_identity": query_identity,
        "context": context,
        "outcomes": outcomes,
        "result_evidence": json_value(
            declared_context.get("result_evidence") or bundle.get("result_evidence") or {}
        ),
        "evidence_quality_ref": "evidence_coverage",
    }
    finalize_canonical_id(state, "state_id", "execution-state")
    return state


def gac_plan_runtime(operator_graph: Mapping[str, Any]) -> float | None:
    nodes = {str(node["id"]): node for node in operator_graph.get("nodes", [])}
    for edge in operator_graph.get("edges", []):
        if edge.get("relation") != "gac_plan":
            continue
        value = (
            nodes.get(str(edge.get("target")), {})
            .get("attributes", {})
            .get("properties", {})
            .get("Actual Total Time")
        )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)
    return None


def prepare_trace_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """Refresh derived views in a document that uses the current trace contract."""
    if not is_trace_document(document):
        raise TraceContractError(
            f"unsupported trace document schema: {document.get('schema_version')!r}"
        )

    prepared = json_value(document)
    operator_graph = prepared.get("operator_execution_graph")
    placement_graph = prepared.get("runtime_placement_graph")
    if not isinstance(operator_graph, Mapping) or not isinstance(placement_graph, Mapping):
        return prepared

    changed = annotate_citus_stage_roles(prepared)
    changed = complete_missing_critical_path(prepared) or changed
    evidence_coverage = prepared.get("evidence_coverage")
    if not isinstance(evidence_coverage, Mapping) or any(
        not isinstance(evidence_coverage.get(key), Mapping)
        or not isinstance(evidence_coverage[key].get("status"), str)
        for key in ("identity", "plans", "timing", "artifacts")
    ):
        changed = True
    distributed_stage_view = prepared.get("distributed_stage_view")
    stage_view_changed = False
    if (
        not isinstance(distributed_stage_view, Mapping)
        or distributed_stage_view.get("schema_version") != DISTRIBUTED_STAGE_VIEW_SCHEMA_VERSION
        or has_duplicate_stage_ids(distributed_stage_view)
    ):
        lifecycle = embedded_intermediate_lifecycle(
            distributed_stage_view if isinstance(distributed_stage_view, Mapping) else {}
        )
        prepared["distributed_stage_view"] = build_distributed_stage_view(
            operator_graph,
            lifecycle if lifecycle.get("result_sets") else None,
        )
        changed = True
        stage_view_changed = True

    intermediate_graph = prepared.get("intermediate_result_graph")
    if (
        not isinstance(intermediate_graph, Mapping)
        or intermediate_graph.get("schema_version") != INTERMEDIATE_RESULT_GRAPH_SCHEMA_VERSION
        or stage_view_changed
    ):
        prepared["intermediate_result_graph"] = build_intermediate_result_graph(
            operator_graph,
            prepared.get("distributed_stage_view")
            if isinstance(prepared.get("distributed_stage_view"), Mapping)
            else {},
            None,
        )
        changed = True

    temporal_view = prepared.get("temporal_execution_view")
    if (
        isinstance(temporal_view, dict)
        and isinstance(prepared.get("intermediate_result_graph"), Mapping)
        and complete_stage_barriers(
            temporal_view,
            prepared["intermediate_result_graph"],
        )
    ):
        changed = True

    diagnostic_metrics = prepared.get("diagnostic_metrics")
    if (
        not isinstance(diagnostic_metrics, Mapping)
        or diagnostic_metrics.get("schema_version") != DIAGNOSTIC_METRICS_SCHEMA_VERSION
    ):
        capture_context = prepared.get("capture_context")
        prepared["diagnostic_metrics"] = build_diagnostic_metrics(
            operator_graph,
            temporal_view if isinstance(temporal_view, Mapping) else {},
            capture_context if isinstance(capture_context, Mapping) else {},
        )
        changed = True

    regime = prepared.get("regime_characterization")
    if (
        not isinstance(regime, Mapping)
        or regime.get("metric_catalog_version") != METRIC_CATALOG_VERSION
    ):
        capture_context = prepared.get("capture_context")
        instrumentation = (
            capture_context.get("instrumentation")
            if isinstance(capture_context, Mapping)
            and isinstance(capture_context.get("instrumentation"), Mapping)
            else {}
        )
        prepared["regime_characterization"] = characterize_regime(
            operator_graph,
            intermediate_result_graph=(
                prepared.get("intermediate_result_graph")
                if isinstance(prepared.get("intermediate_result_graph"), Mapping)
                else {}
            ),
            instrumentation=instrumentation,
        )
        prepared["plan_template_view"] = build_plan_template_view(operator_graph)
        changed = True

    execution_state = prepared.get("execution_state")
    if isinstance(execution_state, dict) and (
        "canonical_trace_ref" not in execution_state
        or "distributed_stage_view_ref" not in execution_state
        or "intermediate_result_graph_ref" not in execution_state
    ):
        execution_state.setdefault("canonical_trace_ref", "canonical_trace")
        execution_state.setdefault("distributed_stage_view_ref", "distributed_stage_view")
        execution_state.setdefault("intermediate_result_graph_ref", "intermediate_result_graph")
        execution_state.pop("state_id", None)
        execution_state["state_id"] = f"execution-state:{digest(execution_state)}"
        changed = True

    canonical_trace = prepared.get("canonical_trace")
    if (
        not isinstance(canonical_trace, Mapping)
        or canonical_trace.get("schema_version") != CANONICAL_TRACE_SCHEMA_VERSION
    ):
        prepared["canonical_trace"] = build_canonical_trace(
            prepared,
            execution_context=(
                execution_state.get("context", {}) if isinstance(execution_state, Mapping) else {}
            ),
        )
        changed = True

    context_snapshot = prepared.get("context_snapshot")
    if (
        not isinstance(context_snapshot, Mapping)
        or context_snapshot.get("schema_version") != CONTEXT_SNAPSHOT_SCHEMA_VERSION
    ):
        prepared["context_snapshot"] = build_context_snapshot(prepared)
        changed = True

    inventory = prepared.get("artifact_inventory")
    validation = validate_trace_document_parts(
        operator_graph, placement_graph, execution_state=prepared.get("execution_state"),
        canonical_trace=prepared.get("canonical_trace"), artifact_inventory=inventory,
    )
    if changed or validation != prepared.get("validation"):
        temporal = prepared.get("temporal_execution_view")
        if isinstance(inventory, Mapping) and isinstance(temporal, Mapping):
            prepared["evidence_coverage"] = build_evidence_coverage(
                operator_graph,
                inventory,
                temporal,
            )
        prepared["validation"] = validation
        prepared["canonical_snapshot"] = build_canonical_snapshot(prepared)
        prepared["execution_account"] = build_execution_account(prepared)
        prepared["diagnosis_overview"] = build_diagnosis_overview(prepared)
        prepared["document_id"] = trace_document_id(prepared)
    else:
        # Accounting remains an evolving post-analysis projection. Rebuild it
        # from the canonical trace so stored examples use current scope and
        # aggregation semantics instead of a stale embedded projection.
        prepared["execution_account"] = build_execution_account(prepared)
        prepared["document_id"] = trace_document_id(prepared)
    validate_trace_document(prepared)
    return prepared


def has_duplicate_stage_ids(view: Mapping[str, Any]) -> bool:
    stage_ids = [
        str(stage.get("stage_id") or "")
        for stage in view.get("stages", [])
        if isinstance(stage, Mapping) and stage.get("stage_id")
    ]
    return len(stage_ids) != len(set(stage_ids))


def annotate_citus_stage_roles(document: dict[str, Any]) -> bool:
    """Recover explicit Citus stage roles from existing plan and edge evidence."""
    graph = document.get("operator_execution_graph")
    if not isinstance(graph, dict):
        return False
    nodes = {str(node.get("id")): node for node in graph.get("nodes", []) if isinstance(node, dict)}
    edges = [edge for edge in graph.get("edges", []) if isinstance(edge, Mapping)]
    roots_by_execution: dict[str, list[dict[str, Any]]] = {}
    stages_by_execution: dict[str, list[Mapping[str, Any]]] = {}
    for edge in edges:
        relation = str(edge.get("relation") or "")
        source = str(edge.get("source") or "")
        target = nodes.get(str(edge.get("target") or ""))
        if target is None:
            continue
        if relation == "regional_plan":
            roots_by_execution.setdefault(source, []).append(target)
        elif relation == "citus_internal_stage_plan":
            stages_by_execution.setdefault(source, []).append(edge)

    changed = False
    for execution_id, roots in roots_by_execution.items():
        execution = nodes.get(execution_id, {})
        region = str(execution.get("attributes", {}).get("region") or "")
        root = roots[0]
        root_attributes = root.setdefault("attributes", {})
        changed |= set_if_missing(root_attributes, "region", region)
        changed |= set_if_missing(root_attributes, "citus_stage_role", "regional_finalization")
        properties = root_attributes.get("properties", {})
        distributed = (
            properties.get("Distributed Query", {}) if isinstance(properties, Mapping) else {}
        )
        subplans = distributed.get("Subplans", []) if isinstance(distributed, Mapping) else []
        subplans = subplans if isinstance(subplans, list) else []

        stage_edges = sorted(
            stages_by_execution.get(execution_id, []),
            key=lambda value: int(value.get("attributes", {}).get("stage_ordinal") or 0),
        )
        for fallback_ordinal, edge in enumerate(stage_edges):
            attributes = edge.get("attributes", {})
            attributes = attributes if isinstance(attributes, Mapping) else {}
            ordinal = int(attributes.get("stage_ordinal") or fallback_ordinal)
            stage = nodes.get(str(edge.get("target") or ""))
            if stage is None:
                continue
            stage_attributes = stage.setdefault("attributes", {})
            changed |= set_if_missing(stage_attributes, "region", region)
            stage_properties = stage_attributes.get("properties", {})
            role = (
                citus_internal_stage_role(stage_properties)
                if isinstance(stage_properties, Mapping)
                else "internal_materialization"
            )
            changed |= set_if_missing(stage_attributes, "citus_stage_role", role)
            changed |= set_if_missing(stage_attributes, "citus_stage_ordinal", ordinal)
            changed |= set_if_missing(
                stage_attributes, "citus_nesting_level", attributes.get("nesting_level")
            )
            changed |= set_if_missing(
                stage_attributes, "stage_duration_ms", attributes.get("duration_ms")
            )
            subplan = subplans[ordinal] if ordinal < len(subplans) else {}
            if isinstance(subplan, Mapping):
                changed |= set_if_missing(
                    stage_attributes,
                    "intermediate_data_size",
                    subplan.get("Intermediate Data Size"),
                )
                changed |= set_if_missing(
                    stage_attributes,
                    "result_destination",
                    subplan.get("Result destination"),
                )
    return changed


def set_if_missing(target: dict[str, Any], key: str, value: Any) -> bool:
    if key in target or value is None or value == "":
        return False
    target[key] = value
    return True


def complete_missing_critical_path(document: dict[str, Any]) -> bool:
    """Derive a missing v5 critical-path summary from existing trace intervals."""
    temporal = document.get("temporal_execution_view")
    if not isinstance(temporal, dict) or isinstance(temporal.get("critical_path"), Mapping):
        return False
    intervals = temporal.get("wall_clock_intervals")
    temporal["critical_path"] = build_interval_critical_path(
        intervals if isinstance(intervals, list) else [],
        get_operator_execution_graph(document),
    )
    return True
