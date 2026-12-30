from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from citracer.core.evidence import OutputPolicy
from citracer.core.model import canonical_json, digest, json_value

ARTIFACT_INVENTORY_SCHEMA_VERSION = "citracer-artifact-inventory-v1"
ARTIFACT_ID_KEY = "_citracer_artifact_id"
GAC_ARTIFACT_ID_KEY = "_citracer_gac_artifact_id"


def prepare_bundle_with_artifacts(
    bundle: Mapping[str, Any],
    *,
    output_policy: OutputPolicy | None = None,
    source_bundle_ref: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Index imported evidence and attach stable artifact IDs to graph nodes."""
    policy = output_policy or OutputPolicy()
    prepared = dict(bundle)
    artifacts: list[dict[str, Any]] = []
    trace_token = str(bundle.get("trace_token") or "")
    collected_at = bundle.get("collected_at")

    gac_plan = prepared.get("gac_plan")
    if gac_plan is not None:
        artifact = artifact_record(
            kind="gac_explain_plan",
            payload=gac_plan,
            trace_token=trace_token,
            collected_at=collected_at,
            identity={"layer": "gac"},
            source_path=bundle.get("gac_plan_source_path"),
            include_payload=policy.embed_artifact_payloads,
        )
        artifacts.append(artifact)
        prepared[GAC_ARTIFACT_ID_KEY] = artifact["artifact_id"]

    for field, kind in (
        ("regional_plans", "regional_explain_plan"),
        ("worker_actual_plans", "worker_auto_explain_plan"),
        ("coordinator_task_plans", "coordinator_task_plan"),
    ):
        records = prepared.get(field)
        if not isinstance(records, (list, tuple)):
            continue
        copied_records: list[Any] = []
        for ordinal, record in enumerate(records):
            if not isinstance(record, Mapping):
                copied_records.append(record)
                continue
            copied_record = dict(record)
            identity = evidence_identity(copied_record, ordinal=ordinal)
            payload = {
                key: value
                for key, value in copied_record.items()
                if key not in {ARTIFACT_ID_KEY, "source_path"}
            }
            artifact = artifact_record(
                kind=kind,
                payload=payload,
                trace_token=trace_token,
                collected_at=copied_record.get("collected_at") or collected_at,
                identity=identity,
                source_path=copied_record.get("source_path"),
                include_payload=policy.embed_artifact_payloads,
            )
            artifacts.append(artifact)
            copied_record[ARTIFACT_ID_KEY] = artifact["artifact_id"]
            copied_records.append(copied_record)
        prepared[field] = copied_records

    observations = prepared.get("physical_observations")
    if isinstance(observations, list) and observations:
        artifacts.append(
            artifact_record(
                kind="ambient_observation_set",
                payload=observations,
                trace_token=trace_token,
                collected_at=collected_at,
                identity={"layer": "host_window", "record_count": len(observations)},
                include_payload=policy.embed_artifact_payloads,
            )
        )

    artifacts.sort(key=lambda item: item["artifact_id"])
    return prepared, {
        "schema_version": ARTIFACT_INVENTORY_SCHEMA_VERSION,
        "artifact_count": len(artifacts),
        "detail_level": policy.detail_level,
        "source_bundle_ref": source_bundle_ref,
        "artifacts": artifacts,
        "interpretation": {
            "payload": (
                "embedded only in full detail; compact documents retain identity, "
                "checksum, and optional source reference"
            ),
            "sha256": "checksum of the canonical JSON payload",
            "source_path": "optional collector path for the individual artifact",
            "source_bundle_ref": "optional caller-provided reference to the source bundle",
        },
    }


def artifact_record(
    *,
    kind: str,
    payload: Any,
    trace_token: str,
    collected_at: Any,
    identity: Mapping[str, Any],
    source_path: Any = None,
    include_payload: bool = False,
) -> dict[str, Any]:
    canonical = canonical_json(payload)
    sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    artifact_id = f"artifact:{digest([kind, identity, sha256])}"
    result = {
        "artifact_id": artifact_id,
        "kind": kind,
        "media_type": "application/json",
        "sha256": sha256,
        "collected_at": collected_at,
        "session_identity": {"trace_token": trace_token, **json_value(identity)},
        "source_path": str(source_path) if source_path else None,
        "parser": {"name": "citracer-collector-import", "version": "1"},
    }
    if include_payload:
        result["payload"] = json_value(payload)
    return result


def evidence_identity(record: Mapping[str, Any], *, ordinal: int) -> dict[str, Any]:
    result: dict[str, Any] = {"ordinal": ordinal}
    for key in (
        "region",
        "fdw_region",
        "global_pid",
        "coordinator_pid",
        "worker_pid",
        "query_id",
        "worker_endpoint",
        "worker_host",
        "application_name",
    ):
        value = record.get(key)
        if value not in (None, ""):
            result[key] = value
    return result
