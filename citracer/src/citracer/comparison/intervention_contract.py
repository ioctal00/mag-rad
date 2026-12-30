from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import TraceContractError, json_value

RESULT_STATUSES = {"equivalent", "not_equivalent", "indeterminate", "not_checked"}


def intervention_identity(manifest: Mapping[str, Any]) -> dict[str, Any]:
    logical_question_id = required(manifest, "logical_question_id")
    action_id = required(manifest, "action_id")
    return {
        "logical_question_id": logical_question_id,
        "action_id": action_id,
        "intervention_id": str(manifest.get("intervention_id") or action_id),
        "declared_at": manifest.get("declared_at"),
        "decision_log_ref": manifest.get("decision_log_ref"),
        "study_role": manifest.get("study_role"),
        "declaration_status": manifest.get("declaration_status"),
        "before_query_identity": json_value(
            manifest.get("before_query_identity") or {}
        ),
        "after_query_identity": json_value(
            manifest.get("after_query_identity") or {}
        ),
    }


def action_contract(manifest: Mapping[str, Any]) -> dict[str, Any]:
    action = manifest.get("action")
    if not isinstance(action, Mapping):
        raise TraceContractError("intervention manifest must contain an action object")
    rollback = action.get("rollback")
    if not isinstance(rollback, Mapping):
        rollback = {}
    changed_fields = json_value(action.get("changed_fields") or [])
    change = action.get("change")
    if not isinstance(change, Mapping) or not change:
        if changed_fields:
            change = {"changed_fields": changed_fields}
        else:
            raise TraceContractError("action.change must declare what was changed")
    target = action.get("target")
    if not isinstance(target, Mapping) or not any(
        value is not None for value in target.values()
    ):
        if action.get("layer"):
            target = {"layer": action.get("layer")}
        else:
            raise TraceContractError("action.target must declare where the change applies")
    scope = action.get("scope") or action.get("layer")
    if not scope:
        raise TraceContractError("action.scope must declare the change scope")
    return {
        "action_id": required(manifest, "action_id"),
        "declared_type": action.get("declared_type") or "unspecified_change",
        "description": action.get("description") or manifest.get("description"),
        "target": json_value(target),
        "scope": scope,
        "change": json_value(change),
        "expected_effect": action.get("expected_effect") or "unspecified",
        "applied_at": action.get("applied_at"),
        "rollback": {
            "required": bool(action.get("rollback_required", bool(rollback))),
            "status": rollback.get("status") or "not_recorded",
            "command": rollback.get("command"),
            "verification": rollback.get("verification"),
            "evidence_ref": rollback.get("evidence_ref"),
        },
    }


def result_contract(manifest: Mapping[str, Any]) -> dict[str, Any]:
    value = manifest.get("result_equivalence")
    if not isinstance(value, Mapping):
        raise TraceContractError("intervention manifest must contain result_equivalence")
    status = str(value.get("status") or "")
    if status not in RESULT_STATUSES:
        raise TraceContractError(
            "result_equivalence.status must be equivalent, not_equivalent, "
            "indeterminate, or not_checked"
        )
    before_signature = value.get("before_signature")
    after_signature = value.get("after_signature")
    if (
        status == "equivalent"
        and before_signature is not None
        and after_signature is not None
        and before_signature != after_signature
    ):
        raise TraceContractError(
            "equivalent result status conflicts with different result signatures"
        )
    return {
        "status": status,
        "rule": value.get("rule"),
        "before_signature": before_signature,
        "after_signature": after_signature,
        "evidence_ref": value.get("evidence_ref"),
        "note": value.get("note"),
    }


def required(value: Mapping[str, Any], key: str) -> str:
    result = str(value.get(key) or "")
    if not result:
        raise TraceContractError(f"intervention manifest is missing {key!r}")
    return result
