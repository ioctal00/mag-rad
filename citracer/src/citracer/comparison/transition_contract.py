from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import TraceContractError, digest, json_value

TRANSITION_MANIFEST_SCHEMA_VERSION = "citracer-transition-manifest-v1"
RESULT_STATUSES = {"equivalent", "not_equivalent", "indeterminate", "not_checked"}


def normalize_transition_manifest(
    value: Mapping[str, Any] | None,
    *,
    before_trace_ids: list[str],
    after_trace_ids: list[str],
) -> dict[str, Any]:
    manifest = value if isinstance(value, Mapping) else {}
    declared_action = manifest.get("declared_action")
    if declared_action is not None and not isinstance(declared_action, Mapping):
        raise TraceContractError("declared_action must be an object or null")
    result = manifest.get("result_contract")
    if result is not None and not isinstance(result, Mapping):
        raise TraceContractError("result_contract must be an object or null")

    normalized = {
        "schema_version": TRANSITION_MANIFEST_SCHEMA_VERSION,
        "before_trace_ids": normalized_ids(
            manifest.get("before_trace_ids"), before_trace_ids
        ),
        "after_trace_ids": normalized_ids(
            manifest.get("after_trace_ids"), after_trace_ids
        ),
        "declared_action": normalize_declared_action(declared_action),
        "result_contract": normalize_result_contract(result),
        "logical_question_id": optional_text(manifest.get("logical_question_id")),
        "label": optional_text(manifest.get("label")),
        "description": optional_text(manifest.get("description")),
        "declared_at": manifest.get("declared_at"),
        "external_refs": json_value(manifest.get("external_refs") or []),
    }
    normalized["transition_id"] = str(
        manifest.get("transition_id") or f"transition:{digest(normalized)}"
    )
    return normalized


def normalize_declared_action(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    payload = json_value(value)
    action_id = optional_text(value.get("action_id"))
    label = optional_text(value.get("label"))
    return {
        "action_id": action_id or f"action:{digest(payload)}",
        "label": label or action_id or "Declared change",
        "description": optional_text(value.get("description")),
        "payload": payload,
    }


def normalize_result_contract(value: Mapping[str, Any] | None) -> dict[str, Any]:
    source = value or {}
    status = str(source.get("status") or "not_checked")
    if status not in RESULT_STATUSES:
        raise TraceContractError(
            "result_contract.status must be equivalent, not_equivalent, "
            "indeterminate, or not_checked"
        )
    before_signature = source.get("before_signature")
    after_signature = source.get("after_signature")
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
        "rule": source.get("rule"),
        "comparison_status": source.get("comparison_status"),
        "before_signature": before_signature,
        "after_signature": after_signature,
        "evidence_ref": json_value(source.get("evidence_ref")),
        "note": source.get("note"),
    }


def normalized_ids(value: Any, fallback: list[str]) -> list[str]:
    source = value if isinstance(value, list) else fallback
    result = sorted({str(item) for item in source if str(item)})
    if not result:
        raise TraceContractError("transition manifest requires at least one trace per side")
    return result


def optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None
