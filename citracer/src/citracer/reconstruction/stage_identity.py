from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from citracer.core.model import canonical_json, digest, json_value

_INTERMEDIATE_NAMESPACE_RE = re.compile(r"\brepartition_(\d+)(?:_\d+_\d+)?\b", re.I)
_IDENTITY_KEYS = {
    "job id",
    "job_id",
    "jobid",
    "subplan id",
    "subplan_id",
    "subplanid",
    "intermediate result id",
    "intermediate_result_id",
}
_RUNTIME_PLAN_KEYS = {
    "actual rows",
    "actual loops",
    "actual startup time",
    "actual total time",
    "rows removed by filter",
    "rows removed by join filter",
    "shared hit blocks",
    "shared read blocks",
    "shared dirtied blocks",
    "shared written blocks",
    "local hit blocks",
    "local read blocks",
    "local dirtied blocks",
    "local written blocks",
    "temp read blocks",
    "temp written blocks",
    "i/o read time",
    "i/o write time",
    "planning time",
    "execution time",
}


def build_citus_stage_identity(
    *,
    region: Any = None,
    regional_global_pid: Any,
    stage_plan: Mapping[str, Any],
    stage_record: Mapping[str, Any] | None = None,
    stage_type: str,
    parent_custom_scan_path: Sequence[Any] | None = None,
    subplan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an event-independent identity for one logical Citus stage.

    Hook timestamps, artifact IDs and generated graph node IDs are intentionally
    excluded. They describe observations of a stage, not the stage itself.
    """
    record = stage_record or {}
    subplan_value = subplan or {}
    explicit_parent_path = first_sequence(
        record,
        ("parent_custom_scan_path", "parent_plan_path", "custom_scan_path"),
    )
    parent_path = list(explicit_parent_path or parent_custom_scan_path or [])
    job_subplan_ids = sorted(
        {
            *identity_values(stage_plan),
            *identity_values(subplan_value),
            *text_values(record, ("job_id", "subplan_id", "query_id")),
        }
    )
    namespaces = sorted(
        {
            *intermediate_namespaces(stage_plan),
            *intermediate_namespaces(subplan_value),
            *intermediate_namespaces(record),
        }
    )
    explicit_ordinal = first_value(record, ("stage_ordinal", "citus_stage_ordinal"))
    structural_fallback = digest(strip_runtime_plan_values(stage_plan), length=32)

    components = {
        "region": str(region or "unknown"),
        "regional_global_pid": str(regional_global_pid or "unknown"),
        "job_subplan_ids": job_subplan_ids,
        "parent_custom_scan_path": parent_path,
        "stage_type": stage_type,
        "intermediate_result_namespaces": namespaces,
        "explicit_stage_ordinal": explicit_ordinal,
        "structural_plan_fingerprint": structural_fallback,
    }
    identity_method = (
        "global_pid_job_path_type_namespace"
        if job_subplan_ids or parent_path or namespaces or explicit_ordinal is not None
        else "global_pid_type_structural_plan_fallback"
    )
    return {
        "stage_id": f"distributed-stage:{digest(components)}",
        "identity_method": identity_method,
        "components": json_value(components),
    }


def node_stage_id(node: Mapping[str, Any]) -> str:
    attributes = mapping(node.get("attributes"))
    explicit = str(attributes.get("canonical_stage_id") or "")
    if explicit:
        return explicit
    properties = mapping(attributes.get("properties"))
    identity = build_citus_stage_identity(
        region=attributes.get("region"),
        regional_global_pid=attributes.get("global_pid"),
        stage_plan=properties,
        stage_record=attributes,
        stage_type=str(attributes.get("citus_stage_role") or "unknown"),
        parent_custom_scan_path=attributes.get("parent_custom_scan_path")
        if isinstance(attributes.get("parent_custom_scan_path"), list)
        else None,
    )
    return str(identity["stage_id"])


def strip_runtime_plan_values(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): strip_runtime_plan_values(nested)
            for key, nested in value.items()
            if str(key).strip().lower() not in _RUNTIME_PLAN_KEYS
        }
    if isinstance(value, list):
        return [strip_runtime_plan_values(item) for item in value]
    return json_value(value)


def identity_values(value: Any) -> set[str]:
    result: set[str] = set()
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if str(key).strip().lower() in _IDENTITY_KEYS and nested not in (None, ""):
                result.add(str(nested))
            result.update(identity_values(nested))
    elif isinstance(value, list):
        for nested in value:
            result.update(identity_values(nested))
    return result


def intermediate_namespaces(value: Any) -> set[str]:
    text = canonical_json(value)
    return {f"repartition_{match}" for match in _INTERMEDIATE_NAMESPACE_RE.findall(text)}


def text_values(value: Mapping[str, Any], keys: Sequence[str]) -> set[str]:
    return {
        str(value[key])
        for key in keys
        if key in value and value[key] not in (None, "", "unknown")
    }


def first_sequence(value: Mapping[str, Any], keys: Sequence[str]) -> Sequence[Any] | None:
    for key in keys:
        nested = value.get(key)
        if isinstance(nested, (list, tuple)):
            return nested
    return None


def first_value(value: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if value.get(key) not in (None, ""):
            return value[key]
    return None


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
