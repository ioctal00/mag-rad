from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.model import digest, json_value
from citracer.core.plan_rows import plan_row_measurement

PLAN_TEMPLATE_SCHEMA_VERSION = "citracer-plan-template-view-v1"
FINGERPRINT_PROPERTIES = (
    "Node Type",
    "Parent Relationship",
    "Join Type",
    "Strategy",
    "Partial Mode",
    "Operation",
    "Scan Direction",
    "Custom Plan Provider",
)


def build_plan_template_view(logical: Mapping[str, Any]) -> dict[str, Any]:
    nodes = {str(node.get("id")): node for node in logical.get("nodes", [])}
    children = plan_children(logical)
    roots = worker_plan_roots(logical)
    task_by_execution = {
        str(edge.get("target")): str(edge.get("source"))
        for edge in logical.get("edges", [])
        if edge.get("relation") == "actual_worker_execution"
    }
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for execution_id, root_id in roots:
        signature = structural_signature(root_id, nodes, children)
        fingerprint = digest(signature, length=32)
        grouped[fingerprint].append(
            {
                "worker_execution_node_id": execution_id,
                "root_operator_node_id": root_id,
                "task_node_id": task_by_execution.get(execution_id),
            }
        )

    templates = [
        aggregate_template(fingerprint, instances, nodes, children)
        for fingerprint, instances in sorted(grouped.items())
    ]
    return {
        "schema_version": PLAN_TEMPLATE_SCHEMA_VERSION,
        "template_count": len(templates),
        "instance_count": len(roots),
        "templates": templates,
        "coverage": {
            "matched_worker_plan_count": len(roots),
            "template_instance_count": sum(
                item["instance_count"] for item in templates
            ),
            "status": "complete" if roots else "unavailable",
        },
        "interpretation": {
            "fingerprint": (
                "operator structure and stable plan strategy properties; shard suffixes and "
                "runtime values are excluded"
            ),
            "time": "EXPLAIN Actual Total Time is inclusive per operator instance",
            "rows": (
                "Actual Rows is retained as rows per loop; effective row flow is "
                "Actual Rows multiplied by Actual Loops"
            ),
            "drill_down": "instance_refs identify the real worker plan behind every summary",
        },
    }


def aggregate_template(
    fingerprint: str,
    instances: list[dict[str, Any]],
    nodes: Mapping[str, Mapping[str, Any]],
    children: Mapping[str, list[tuple[int, str]]],
) -> dict[str, Any]:
    by_path: dict[tuple[int, ...], list[dict[str, Any]]] = defaultdict(list)
    instance_refs = []
    for instance in instances:
        execution = nodes.get(str(instance["worker_execution_node_id"]), {})
        task = nodes.get(str(instance.get("task_node_id") or ""), {})
        execution_attrs = mapping(execution.get("attributes"))
        task_attrs = mapping(task.get("attributes"))
        instance_ref = {
            **instance,
            "region": execution_attrs.get("region"),
            "worker_host": execution_attrs.get("worker_host"),
            "worker_pid": execution_attrs.get("worker_pid"),
            "task_id": task_attrs.get("task_id"),
            "shard_id": task_attrs.get("shard_id"),
        }
        instance_refs.append(instance_ref)
        collect_instance_paths(
            str(instance["root_operator_node_id"]),
            nodes,
            children,
            (),
            instance_ref,
            by_path,
        )

    operators = []
    for path, values in sorted(by_path.items()):
        properties = mapping(values[0]["properties"])
        times = numeric_values(values, "Actual Total Time")
        row_measurements = [
            plan_row_measurement(mapping(item.get("properties"))) for item in values
        ]
        rows_per_loop = numeric_mapping_values(
            row_measurements, "actual_rows_per_loop"
        )
        effective_rows_total = numeric_mapping_values(
            row_measurements, "effective_rows_total"
        )
        spill_instances = [item for item in values if spill_observed(item["properties"])]
        operators.append(
            {
                "template_operator_id": f"template-op:{fingerprint}:{'.'.join(map(str, path)) or 'root'}",
                "path": list(path),
                "node_type": properties.get("Node Type") or "Operator",
                "parent_relationship": properties.get("Parent Relationship"),
                "relation_pattern": normalized_relation(properties.get("Relation Name")),
                "instance_count": len(values),
                "time_ms": distribution(times),
                "actual_rows": distribution(rows_per_loop),
                "actual_rows_per_loop": distribution(rows_per_loop),
                "effective_rows_total": distribution(effective_rows_total),
                "row_accounting": {
                    "scope": "parent_operator_summary",
                    "parallel_detail_policy": "parent_summary_only",
                },
                "spill": {
                    "observed_instance_count": len(spill_instances),
                    "instance_count": len(values),
                    "fraction": (
                        len(spill_instances) / len(values) if values else None
                    ),
                },
                "instance_refs": [
                    {
                        "operator_node_id": item["operator_node_id"],
                        **item["instance_ref"],
                    }
                    for item in values
                ],
            }
        )

    edges = []
    operator_by_path = {tuple(item["path"]): item for item in operators}
    for path, operator in operator_by_path.items():
        if not path:
            continue
        parent = operator_by_path.get(path[:-1])
        if parent is None:
            continue
        edges.append(
            {
                "source": parent["template_operator_id"],
                "target": operator["template_operator_id"],
                "child_index": path[-1],
            }
        )

    root_operator = next(item for item in operators if not item["path"])
    template = {
        "template_id": f"plan-template:{fingerprint}",
        "structural_fingerprint": fingerprint,
        "root_node_type": root_operator["node_type"],
        "instance_count": len(instances),
        "operator_count": len(operators),
        "operators": operators,
        "edges": edges,
        "instance_refs": sorted(
            instance_refs,
            key=lambda item: (
                str(item.get("region")),
                str(item.get("worker_host")),
                str(item.get("task_id")),
                str(item.get("worker_execution_node_id")),
            ),
        ),
    }
    template["template_digest"] = digest(json_value(template), length=32)
    return template


def worker_plan_roots(logical: Mapping[str, Any]) -> list[tuple[str, str]]:
    matched = {
        str(edge.get("target"))
        for edge in logical.get("edges", [])
        if edge.get("relation") in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
            "repartition_stage_worker_execution",
        }
    }
    return sorted(
        (
            str(edge.get("source")),
            str(edge.get("target")),
        )
        for edge in logical.get("edges", [])
        if edge.get("relation") == "actual_worker_plan"
        and str(edge.get("source")) in matched
    )


def plan_children(
    logical: Mapping[str, Any]
) -> dict[str, list[tuple[int, str]]]:
    result: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for edge in logical.get("edges", []):
        if edge.get("relation") != "plan_child":
            continue
        attributes = mapping(edge.get("attributes"))
        result[str(edge.get("source"))].append(
            (int(attributes.get("child_index") or 0), str(edge.get("target")))
        )
    for values in result.values():
        values.sort()
    return result


def structural_signature(
    node_id: str,
    nodes: Mapping[str, Mapping[str, Any]],
    children: Mapping[str, list[tuple[int, str]]],
) -> dict[str, Any]:
    properties = mapping(mapping(nodes[node_id].get("attributes")).get("properties"))
    return {
        "properties": {
            key: properties.get(key)
            for key in FINGERPRINT_PROPERTIES
            if properties.get(key) is not None
        },
        "relation_pattern": normalized_relation(properties.get("Relation Name")),
        "children": [
            {
                "child_index": child_index,
                "signature": structural_signature(child_id, nodes, children),
            }
            for child_index, child_id in children.get(node_id, [])
        ],
    }


def collect_instance_paths(
    node_id: str,
    nodes: Mapping[str, Mapping[str, Any]],
    children: Mapping[str, list[tuple[int, str]]],
    path: tuple[int, ...],
    instance_ref: Mapping[str, Any],
    target: dict[tuple[int, ...], list[dict[str, Any]]],
) -> None:
    node = nodes[node_id]
    properties = mapping(mapping(node.get("attributes")).get("properties"))
    target[path].append(
        {
            "operator_node_id": node_id,
            "properties": properties,
            "instance_ref": dict(instance_ref),
        }
    )
    for child_index, child_id in children.get(node_id, []):
        collect_instance_paths(
            child_id,
            nodes,
            children,
            (*path, child_index),
            instance_ref,
            target,
        )


def distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "availability": "unavailable",
            "observed_count": 0,
            "min": None,
            "p50": None,
            "p95": None,
            "max": None,
        }
    ordered = sorted(values)
    return {
        "availability": "complete",
        "observed_count": len(ordered),
        "min": ordered[0],
        "p50": quantile(ordered, 0.50),
        "p95": quantile(ordered, 0.95),
        "max": ordered[-1],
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


def numeric_values(values: list[dict[str, Any]], property_name: str) -> list[float]:
    result = []
    for item in values:
        value = mapping(item["properties"]).get(property_name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        result.append(float(value))
    return result


def numeric_mapping_values(
    values: list[Mapping[str, Any]], property_name: str
) -> list[float]:
    result = []
    for item in values:
        value = item.get(property_name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if math.isfinite(number):
            result.append(number)
    return result


def spill_observed(properties: Mapping[str, Any]) -> bool:
    for key in ("Temp Written Blocks", "Temp Read Blocks", "Disk Usage"):
        value = properties.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    batches = properties.get("Hash Batches")
    if isinstance(batches, (int, float)) and not isinstance(batches, bool) and batches > 1:
        return True
    return "external" in str(properties.get("Sort Method") or "").lower()


def normalized_relation(value: Any) -> str | None:
    if not value:
        return None
    return re.sub(r"_\d+$", "_#", str(value))


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
