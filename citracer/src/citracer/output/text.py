from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.trace.document import get_operator_execution_graph, get_runtime_placement_graph
from citracer.core.model import index_nodes
from citracer.core.plan_rows import plan_row_measurement


def render_text(document: Mapping[str, Any], *, task_mode: str = "summary") -> str:
    logical = get_operator_execution_graph(document)
    physical = get_runtime_placement_graph(document)
    regime = document["regime_characterization"]
    validation = document["validation"]
    lines = [
        f"Trace: {document['trace_token']}",
        f"Validation: {'complete' if validation['complete'] else 'partial'}",
        "",
        "OPERATOR EXECUTION",
    ]
    lines.extend(render_logical(logical, task_mode=task_mode))
    lines.extend(["", "RUNTIME PLACEMENT"])
    lines.extend(render_physical(physical))
    lines.extend(["", "REGIME CHARACTERIZATION"])
    lines.extend(render_regime(regime))
    return "\n".join(lines) + "\n"


def render_logical(logical: Mapping[str, Any], *, task_mode: str) -> list[str]:
    nodes = index_nodes(logical)
    children: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for edge in logical.get("edges", []):
        if edge.get("relation") in {"auxiliary_worker_evidence", "unclassified_worker_evidence"}:
            continue
        children[str(edge["source"])].append(edge)
    for values in children.values():
        values.sort(key=edge_order)

    root = str(logical["root_node_id"])
    result: list[str] = []

    def visit(node_id: str, prefix: str, relation: str | None, active: set[str]) -> None:
        node = nodes.get(node_id)
        if node is None:
            return
        result.append(f"{prefix}{relation + ': ' if relation else ''}{node_label(node)}")
        if node_id in active:
            result.append(f"{prefix}  [cycle suppressed]")
            return
        next_active = {*active, node_id}
        edges = children.get(node_id, [])
        if task_mode == "summary":
            task_edges = [edge for edge in edges if edge.get("relation") == "citus_task"]
            other_edges = [edge for edge in edges if edge.get("relation") != "citus_task"]
            if task_edges:
                workers = Counter(
                    str(
                        nodes[str(edge["target"])]
                        .get("attributes", {})
                        .get("worker_endpoint")
                        or "unknown"
                    )
                    for edge in task_edges
                )
                result.append(
                    f"{prefix}  citus_tasks: {len(task_edges)} across "
                    + ", ".join(f"{worker}={count}" for worker, count in sorted(workers.items()))
                )
                edges = other_edges
        for edge in edges:
            visit(
                str(edge["target"]),
                prefix + "  ",
                str(edge["relation"]),
                next_active,
            )

    visit(root, "", None, set())
    if logical.get("issues"):
        result.append(f"Issues: {len(logical['issues'])}")
        result.extend(f"  - {issue['code']}" for issue in logical["issues"])
    return result


def render_physical(physical: Mapping[str, Any]) -> list[str]:
    nodes = index_nodes(physical)
    lines = []
    for node in sorted(nodes.values(), key=lambda item: physical_label(item)):
        lines.append(f"- {physical_label(node)}")
    for edge in sorted(
        physical.get("edges", []),
        key=lambda item: (
            str(item.get("source")),
            str(item.get("relation")),
            str(item.get("target")),
        ),
    ):
        lines.append(
            f"  {physical_label(nodes[str(edge['source'])])} "
            f"--{edge['relation']}--> {physical_label(nodes[str(edge['target'])])}"
        )
    ambient = physical.get("ambient_observations", [])
    if ambient:
        lines.append(f"Ambient observations retained as context: {len(ambient)}")
    return lines


def render_regime(regime: Mapping[str, Any]) -> list[str]:
    lines = []
    for domain in regime.get("domains", []):
        patterns = ", ".join(domain.get("patterns", [])) or "no structural pattern asserted"
        lines.append(
            f"- {domain['name']} [{domain['evidence_status']}]: {patterns}"
        )
        for item in domain.get("signals", []):
            value = (
                "NA"
                if item.get("value") is None
                else format_value(item.get("value"))
            )
            lines.append(f"    {item['name']} = {value} {item['unit']}")
    return lines


def node_label(node: Mapping[str, Any]) -> str:
    kind = str(node.get("kind"))
    attrs = node.get("attributes", {})
    if kind.endswith("_operator"):
        props = attrs.get("properties", {})
        details = []
        if props.get("Actual Rows") is not None:
            rows = plan_row_measurement(props)
            details.append(
                f"rows/loop={format_value(rows['actual_rows_per_loop'])}"
            )
            if rows.get("actual_loops") not in (None, 1):
                details.append(
                    f"rows_total={format_value(rows['effective_rows_total'])}"
                )
        if props.get("Actual Total Time") is not None:
            details.append(f"time={format_value(props['Actual Total Time'])} ms")
        return f"{kind} {props.get('Node Type', 'Unknown')}" + (
            f" ({', '.join(details)})" if details else ""
        )
    if kind == "regional_execution":
        return f"regional execution region={attrs.get('region')} pid={attrs.get('global_pid')}"
    if kind == "fdw_dispatch":
        return f"FDW dispatch region={attrs.get('region') or 'unknown'}"
    if kind == "citus_task":
        return (
            f"Citus task shard={attrs.get('shard_id') or '?'} "
            f"worker={attrs.get('worker_endpoint') or '?'}"
        )
    if kind == "worker_execution":
        host = attrs.get("worker_host") or attrs.get("worker_endpoint")
        return f"actual worker execution host={host}"
    return kind


def physical_label(node: Mapping[str, Any]) -> str:
    attrs = node.get("attributes", {})
    role = attrs.get("role") or node.get("kind")
    identity = attrs.get("host") or attrs.get("endpoint") or attrs.get("machine_id")
    region = f"/{attrs['region']}" if attrs.get("region") else ""
    return f"{role}{region}:{identity}"


def edge_order(edge: Mapping[str, Any]) -> tuple[int, str, str]:
    order = {
        "gac_plan": 0,
        "plan_child": 1,
        "fdw_dispatch": 2,
        "dispatches_to": 3,
        "regional_plan": 4,
        "citus_task": 5,
        "actual_worker_execution": 6,
        "actual_worker_plan": 7,
    }
    relation = str(edge.get("relation"))
    return order.get(relation, 99), relation, str(edge.get("target"))


def format_value(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
