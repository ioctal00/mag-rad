from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.analysis.measurement_contract import with_measurement_definition
from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SEMANTICS
from citracer.core.model import digest, json_value


BOUNDARY_MEASUREMENT_DEFINITIONS = {
    ("region_to_gac", "rows"): (
        "fdw.application_stream_received_rows.v1",
        None,
    ),
    ("region_to_gac", "bytes"): (
        "fdw.application_stream_received_bytes.v1",
        "postgres_stream_including_tls_framing",
    ),
    ("worker_to_region", "rows"): ("citus.task_result_rows.v1", None),
    ("worker_to_region", "bytes"): (
        "citus.task_result_payload_bytes.v1",
        "citus_tuple_data_received_result_field",
    ),
    ("coordinator_local_task", "rows"): (
        "citus.coordinator_local_task_result_rows.v1",
        None,
    ),
    ("coordinator_local_task", "bytes"): (
        "citus.coordinator_local_task_result_payload_bytes.v1",
        "citus_tuple_data_received_result_field",
    ),
    ("worker_to_worker_repartition", "rows"): (
        "citus.repartition_unique_bound_fragment_rows.v1",
        None,
    ),
    ("worker_to_worker_repartition", "bytes"): (
        "citus.repartition_fetch_batch_bytes.v1",
        CITUS_FETCH_BATCH_BYTE_SEMANTICS,
    ),
    ("worker_to_region_repartition", "rows"): (
        "citus.repartition_coordinator_fetch_bound_fragment_rows.v1",
        None,
    ),
    ("worker_to_region_repartition", "bytes"): (
        "citus.repartition_coordinator_fetch_batch_bytes.v1",
        CITUS_FETCH_BATCH_BYTE_SEMANTICS,
    ),
}

BOUNDARY_RELATIONS = {"dispatches_to", "citus_task", "member_of_transfer_batch"}
ARTIFACT_PATH_RELATIONS = {
    "transferred_by",
    "member_of_transfer_batch",
    "materializes",
    "delivers_replica",
    "loaded_into_tuplestore",
    "emits_function_scan_tuples",
}


BOUNDARY_ALIGNMENT_LEVELS = (
    "exact_entity",
    "branch_scope",
    "semantic_scope",
    "rollup_scope",
    "mechanism_only",
)


def boundary_comparison_contract(
    *,
    exact: Mapping[str, Any],
    semantic: Mapping[str, Any],
    rollup: Mapping[str, Any],
    mechanism: Mapping[str, Any],
    branch: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Comparison keys from the narrowest to the broadest alignment level.

    ``branch`` names the same logical boundary independently of the plan shape
    around it: an FDW branch by region and remote SQL, a Citus task boundary by
    its server. Without one, the branch level falls back to the semantic scope.
    """
    identities = {
        "exact_entity": json_value(exact),
        "branch_scope": json_value(
            {"alignment": "branch", **(branch if branch is not None else semantic)}
        ),
        "semantic_scope": json_value(semantic),
        "rollup_scope": json_value(rollup),
        "mechanism_only": json_value(mechanism),
    }
    return {
        "comparison_keys": {
            level: f"boundary-{level}:{digest(identity)}"
            for level, identity in identities.items()
        },
        "comparison_identities": identities,
        "comparison_levels": list(identities),
    }


def define_boundary_measurement(
    measurement: Mapping[str, Any], boundary_kind: str, dimension: str
) -> dict[str, Any]:
    definition_id, payload_semantics = BOUNDARY_MEASUREMENT_DEFINITIONS[
        (boundary_kind, dimension)
    ]
    return with_measurement_definition(
        measurement,
        metric_definition_id=definition_id,
        scope_semantics=f"typed_boundary:{boundary_kind}",
        payload_semantics=payload_semantics,
        aggregation_law="additive_across_nonduplicated_boundary_records",
    )
