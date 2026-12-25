from __future__ import annotations

import hashlib
import json
import math
from typing import Any

IDENTITY_FIELDS = (
    "Node Type",
    "Parent Relationship",
    "Custom Plan Provider",
    "Relation Name",
    "Schema",
    "Alias",
    "Index Name",
    "Join Type",
    "Function Name",
    "Hash Cond",
    "Join Filter",
    "Filter",
    "Index Cond",
    "Recheck Cond",
)

DIRECT_METRIC_FIELDS = (
    "Actual Rows",
    "Actual Loops",
    "Shared Hit Blocks",
    "Shared Read Blocks",
    "Shared Dirtied Blocks",
    "Shared Written Blocks",
    "Temp Read Blocks",
    "Temp Written Blocks",
    "Sort Method",
    "Sort Space Used",
    "Sort Space Type",
    "Hash Batches",
    "Batches",
    "Peak Memory Usage",
    "Workers Planned",
    "Workers Launched",
)


def compare_plan_documents(
    hook_document: dict[str, Any], auto_explain_document: dict[str, Any]
) -> dict[str, Any]:
    """Compare two collectors without treating elapsed timing as plan identity."""

    hook_root = plan_root(hook_document)
    auto_root = plan_root(auto_explain_document)
    hook_nodes = flatten_plan(hook_root)
    auto_nodes = flatten_plan(auto_root)
    hook_structure = [identity for _, identity, _ in hook_nodes]
    auto_structure = [identity for _, identity, _ in auto_nodes]
    hook_fingerprint = digest(hook_structure)
    auto_fingerprint = digest(auto_structure)

    mismatches: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    if hook_fingerprint == auto_fingerprint:
        for (path, _, hook_node), (_, _, auto_node) in zip(
            hook_nodes, auto_nodes, strict=True
        ):
            for field in DIRECT_METRIC_FIELDS:
                hook_has = field in hook_node
                auto_has = field in auto_node
                if not hook_has or not auto_has:
                    if hook_has != auto_has:
                        unavailable.append(
                            {
                                "path": path,
                                "field": field,
                                "hook_available": hook_has,
                                "auto_explain_available": auto_has,
                            }
                        )
                    continue
                if not metric_equal(hook_node[field], auto_node[field]):
                    mismatches.append(
                        {
                            "path": path,
                            "field": field,
                            "hook": hook_node[field],
                            "auto_explain": auto_node[field],
                        }
                    )

    return {
        "structural_match": hook_fingerprint == auto_fingerprint,
        "direct_metrics_match": hook_fingerprint == auto_fingerprint and not mismatches,
        "operator_count": len(hook_nodes) if len(hook_nodes) == len(auto_nodes) else None,
        "hook_operator_count": len(hook_nodes),
        "auto_explain_operator_count": len(auto_nodes),
        "hook_structural_fingerprint": hook_fingerprint,
        "auto_explain_structural_fingerprint": auto_fingerprint,
        "metric_mismatches": mismatches,
        "availability_differences": unavailable,
        "excluded_from_equality": [
            "query text",
            "planning time",
            "execution time",
            "per-operator elapsed timing",
        ],
    }


def plan_root(document: dict[str, Any]) -> dict[str, Any]:
    plan = document.get("plan")
    if not isinstance(plan, dict):
        raise ValueError("collector document does not contain a plan object")
    root = plan.get("Plan")
    if not isinstance(root, dict):
        raise ValueError("collector plan does not contain a Plan root")
    return root


def flatten_plan(
    root: dict[str, Any], path: str = "0"
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    identity = {field: root[field] for field in IDENTITY_FIELDS if field in root}
    nodes = [(path, identity, root)]
    children = root.get("Plans")
    if isinstance(children, list):
        for index, child in enumerate(children):
            if isinstance(child, dict):
                nodes.extend(flatten_plan(child, f"{path}.{index}"))
    return nodes


def metric_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
    return left == right


def digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
