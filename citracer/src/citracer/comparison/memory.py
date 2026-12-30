from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from citracer.trace.document import get_operator_execution_graph, validate_trace_document
from citracer.core.model import TraceContractError, canonical_json, digest, json_value
from citracer.comparison.trace_diff import TRACE_DIFF_RESULT_SCHEMA_VERSION

EPISODE_MEMORY_SCHEMA_VERSION = "citracer-episode-memory-v1"
RETRIEVAL_RESULT_SCHEMA_VERSION = "citracer-retrieval-result-v1"
FEATURE_CONTRACT_SCHEMA_VERSION = "citracer-regime-feature-contract-v1"
OPERATOR_KINDS = {"gac_operator", "regional_operator", "worker_operator"}
LAYER_BY_KIND = {
    "gac_operator": "gac",
    "regional_operator": "regional",
    "worker_operator": "worker",
}
DEFAULT_CONTEXT_PATHS = (
    "dataset.snapshot_id",
    "topology.logical_regions",
    "versions.postgresql",
    "versions.citus",
)


def build_episode_memory(
    episodes: Iterable[
        tuple[
            Mapping[str, Any],
            Mapping[str, Any],
            Mapping[str, Any],
            Mapping[str, Any] | None,
        ]
    ],
) -> dict[str, Any]:
    entries = [
        build_memory_entry(diff, before, after, source=source)
        for diff, before, after, source in episodes
    ]
    entries.sort(key=lambda value: (str(value.get("observed_at") or ""), value["episode_id"]))
    memory = {
        "schema_version": EPISODE_MEMORY_SCHEMA_VERSION,
        "entry_count": len(entries),
        "entries": entries,
        "interpretation": {
            "unit": "reusable before/after episode with a typed measured diff",
            "purpose": "retrieval of relevant measured experience",
            "automatic_action_recommendation": False,
        },
    }
    memory["memory_id"] = f"episode-memory:{digest(memory)}"
    return memory


def build_memory_entry(
    diff: Mapping[str, Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if diff.get("schema_version") != TRACE_DIFF_RESULT_SCHEMA_VERSION:
        raise TraceContractError("episode memory requires a Citracer trace diff result")
    construction = diff.get("construction_status") or {}
    comparability = diff.get("comparability") or {}
    transition = diff.get("transition_manifest") or {}
    result_contract = diff.get("outcome", {}).get("result_contract") or {}
    reusable = (
        construction.get("status") == "complete"
        and result_contract.get("status") == "equivalent"
        and transition.get("declared_action") is not None
    )
    if not reusable:
        raise TraceContractError("only reusable trace diffs enter episode memory")
    before_validation = validate_trace_document(before)
    after_validation = validate_trace_document(after)
    if not before_validation["complete"] or not after_validation["complete"]:
        raise TraceContractError("episode memory requires complete before and after traces")
    verify_trace_reference(diff, before, "before")
    verify_trace_reference(diff, after, "after")

    logical_question_id = transition.get("logical_question_id")
    before_identity = merged_query_identity(before, None, logical_question_id)
    after_identity = merged_query_identity(after, None, logical_question_id)
    entry = {
        "diff_id": diff.get("diff_id"),
        "observed_at": transition.get("declared_at"),
        "pre_state": state_summary(before, before_identity),
        "action": json_value(transition.get("declared_action")),
        "post_state": state_summary(after, after_identity),
        "validation": {
            "construction_status": json_value(construction),
            "comparability": json_value(comparability),
            "result_contract": json_value(result_contract),
        },
        "measured_transition": {
            "runtime_outcome": json_value(
                diff.get("outcome", {}).get("runtime") or {}
            ),
            "structured_diff": compact_structured_diff(
                diff.get("views") or {}
            ),
            "change_count": int(diff.get("change_count") or 0),
            "full_diff_ref": diff.get("diff_id"),
        },
        "source": json_value(source or {}),
    }
    entry["episode_id"] = f"episode:{digest(entry)}"
    return entry


def retrieve_experiences(
    current: Mapping[str, Any],
    memory: Mapping[str, Any],
    *,
    query_identity: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    feature_contract: Mapping[str, Any] | None = None,
    top_k: int = 5,
    minimum_structural_similarity: float = 0.25,
    required_context_paths: Sequence[str] = DEFAULT_CONTEXT_PATHS,
    allow_unknown_context: bool = False,
    allow_partial_evidence: bool = False,
) -> dict[str, Any]:
    if memory.get("schema_version") != EPISODE_MEMORY_SCHEMA_VERSION:
        raise TraceContractError("unsupported episode memory schema")
    if top_k < 1:
        raise TraceContractError("top_k must be positive")
    if not 0 <= minimum_structural_similarity <= 1:
        raise TraceContractError("minimum structural similarity must be in [0, 1]")
    validate_trace_document(current)
    current_identity = merged_query_identity(current, query_identity, None)
    current_context = execution_context(current)
    current_structure = operator_profile(current)
    current_regime = regime_profile(current)
    current_evidence = evidence_gate(current)
    current_topology = topology_gate(current_context, current_context)

    eligible_entries = []
    excluded_entries = []
    for entry in memory.get("entries", []):
        temporal = temporal_eligibility(entry.get("observed_at"), as_of)
        context = context_compatibility(
            current_context,
            entry.get("pre_state", {}).get("context") or {},
            required_context_paths,
        )
        entry_evidence = entry.get("pre_state", {}).get("evidence_gate") or {}
        evidence = {
            "current": current_evidence,
            "memory": json_value(entry_evidence),
            "status": (
                "sufficient"
                if current_evidence["status"] == "complete"
                and entry_evidence.get("status") == "complete"
                else "insufficient"
            ),
        }
        topology = topology_gate(
            current_context,
            entry.get("pre_state", {}).get("context") or {},
        )
        audit = {
            "episode_id": entry.get("episode_id"),
            "temporal": temporal,
            "context": context,
            "topology": topology,
            "evidence": evidence,
        }
        context_eligible = context["status"] == "compatible" or (
            allow_unknown_context and context["status"] == "unknown"
        )
        topology_eligible = topology["status"] == "compatible" or (
            allow_unknown_context and topology["status"] == "unknown"
        )
        evidence_eligible = evidence["status"] == "sufficient" or allow_partial_evidence
        audit["eligible"] = (
            temporal["eligible"]
            and context_eligible
            and topology_eligible
            and evidence_eligible
        )
        if not audit["eligible"]:
            excluded_entries.append(audit)
            continue
        eligible_entries.append((entry, context))

    tiers: list[dict[str, Any]] = []
    exact = [
        candidate(entry, context, "same_normalized_sql", 1.0)
        for entry, context in eligible_entries
        if same_nonempty(
            current_identity.get("normalized_sql_hash"),
            entry.get("pre_state", {})
            .get("query_identity", {})
            .get("normalized_sql_hash"),
        )
    ]
    tiers.append(tier("same_normalized_sql", exact, top_k))

    logical = [
        candidate(entry, context, "same_logical_question_id", 1.0)
        for entry, context in eligible_entries
        if same_nonempty(
            current_identity.get("logical_question_id"),
            entry.get("pre_state", {})
            .get("query_identity", {})
            .get("logical_question_id"),
        )
    ]
    tiers.append(tier("same_logical_question_id", logical, top_k))

    structural = []
    for entry, context in eligible_entries:
        similarity = weighted_jaccard(
            current_structure,
            Counter(entry.get("pre_state", {}).get("operator_profile") or {}),
        )
        if similarity < minimum_structural_similarity:
            continue
        structural.append(candidate(entry, context, "structural_similarity", similarity))
    tiers.append(tier("structural_similarity", structural, top_k))

    regime_candidates = []
    numeric_status = "not_requested"
    if feature_contract is not None:
        validate_feature_contract(feature_contract)
        numeric_status = "evaluated"
        for entry, context in eligible_entries:
            comparison = regime_distance(
                current_regime,
                entry.get("pre_state", {}).get("regime_profile") or {},
                feature_contract,
            )
            if not comparison["covered"]:
                continue
            value = candidate(
                entry,
                context,
                "regime_similarity",
                1.0 / (1.0 + comparison["distance"]),
            )
            value["regime_distance"] = comparison
            regime_candidates.append(value)
    tiers.append(tier("regime_similarity", regime_candidates, top_k, status=numeric_status))

    selected = next((item for item in tiers if item["candidate_count"]), None)
    result = {
        "schema_version": RETRIEVAL_RESULT_SCHEMA_VERSION,
        "query": {
            "state_id": current.get("execution_state", {}).get("state_id"),
            "query_identity": current_identity,
            "as_of": as_of,
            "required_context_paths": list(required_context_paths),
            "allow_unknown_context": allow_unknown_context,
            "allow_partial_evidence": allow_partial_evidence,
        },
        "hard_gate": {
            "current_evidence": current_evidence,
            "current_topology": current_topology,
            "required": [
                "earlier episode",
                "compatible execution context",
                "same topology class",
                "complete evidence unless explicitly overridden",
            ],
        },
        "selected_tier": selected["tier_id"] if selected else None,
        "abstained": selected is None,
        "abstention_reason": (
            None
            if selected
            else (
                "current trace has insufficient evidence"
                if current_evidence["status"] != "complete" and not allow_partial_evidence
                else "no episode passed temporal, context, topology, and evidence gates"
            )
        ),
        "tiers": tiers,
        "excluded_entries": excluded_entries,
        "interpretation": {
            "result_kind": "relevant measured experiences, not an action recommendation",
            "tier_order": [item["tier_id"] for item in tiers],
            "physical_similarity_guarantees_same_action_response": False,
            "missing_outcome_is_zero": False,
        },
    }
    result["retrieval_id"] = f"retrieval:{digest(result)}"
    return result


def state_summary(
    document: Mapping[str, Any], query_identity: Mapping[str, Any]
) -> dict[str, Any]:
    state = document.get("execution_state") or {}
    return {
        "state_id": state.get("state_id") or document.get("document_id"),
        "trace_document_id": document.get("document_id"),
        "trace_token": document.get("trace_token"),
        "query_identity": json_value(query_identity),
        "context": json_value(execution_context(document)),
        "outcomes": json_value(state.get("outcomes") or {}),
        "operator_profile": dict(sorted(operator_profile(document).items())),
        "regime_profile": regime_profile(document),
        "evidence_coverage": json_value(document.get("evidence_coverage") or {}),
        "evidence_gate": evidence_gate(document),
        "topology_class": topology_class(execution_context(document)),
    }


def merged_query_identity(
    document: Mapping[str, Any],
    override: Mapping[str, Any] | None,
    logical_question_id: Any,
) -> dict[str, Any]:
    result = dict(document.get("execution_state", {}).get("query_identity") or {})
    if isinstance(override, Mapping):
        result.update({str(key): json_value(value) for key, value in override.items()})
    if logical_question_id and not result.get("logical_question_id"):
        result["logical_question_id"] = str(logical_question_id)
    return result


def operator_profile(document: Mapping[str, Any]) -> Counter[str]:
    result: Counter[str] = Counter()
    for node in get_operator_execution_graph(document).get("nodes", []):
        kind = str(node.get("kind") or "")
        if kind not in OPERATOR_KINDS:
            continue
        properties = node.get("attributes", {}).get("properties", {})
        token = "|".join(
            (
                LAYER_BY_KIND[kind],
                str(properties.get("Node Type") or "unknown"),
                normalized_relation(properties.get("Relation Name")),
                str(properties.get("Join Type") or ""),
            )
        )
        result[token] += 1
    return result


def regime_profile(document: Mapping[str, Any]) -> dict[str, float]:
    result: dict[str, float] = {}
    for domain in document.get("regime_characterization", {}).get("domains", []):
        domain_id = str(domain.get("domain_id") or "")
        for signal in domain.get("signals", []):
            value = signal.get("value")
            if isinstance(value, bool):
                value = float(value)
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                continue
            result[f"{domain_id}.{signal.get('name')}"] = float(value)
    return dict(sorted(result.items()))


def weighted_jaccard(left: Counter[str], right: Counter[str]) -> float:
    keys = set(left) | set(right)
    denominator = sum(max(left[key], right[key]) for key in keys)
    if denominator == 0:
        return 0.0
    return sum(min(left[key], right[key]) for key in keys) / denominator


def context_compatibility(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    required_paths: Sequence[str],
) -> dict[str, Any]:
    comparisons = []
    missing = []
    mismatches = []
    for path in required_paths:
        before = path_value(left, path)
        after = path_value(right, path)
        if before is None or after is None:
            missing.append(path)
            continue
        equal = comparable_context_value(before) == comparable_context_value(after)
        comparisons.append({"path": path, "current": before, "memory": after, "equal": equal})
        if not equal:
            mismatches.append(path)
    if mismatches:
        status = "incompatible"
    elif missing:
        status = "unknown"
    else:
        status = "compatible"
    return {
        "status": status,
        "required_paths": list(required_paths),
        "comparisons": comparisons,
        "missing_paths": missing,
        "mismatched_paths": mismatches,
    }


def evidence_gate(document: Mapping[str, Any]) -> dict[str, Any]:
    validation = validate_trace_document(document)
    snapshot_quality = (
        document.get("canonical_snapshot", {}).get("quality", {})
        if isinstance(document.get("canonical_snapshot"), Mapping)
        else {}
    )
    snapshot_status = str(snapshot_quality.get("status") or "unknown")
    complete = bool(validation.get("complete")) and snapshot_status == "complete"
    return {
        "status": "complete" if complete else "partial",
        "trace_validation_complete": bool(validation.get("complete")),
        "snapshot_quality": snapshot_status,
        "incomplete_layers": list(validation.get("incomplete_layers") or []),
    }


def topology_class(context: Mapping[str, Any]) -> str | None:
    topology = context.get("topology")
    if not isinstance(topology, Mapping):
        return None
    declared = topology.get("topology_class")
    if declared:
        return str(declared)
    regions = topology.get("logical_regions")
    if not isinstance(regions, (list, tuple)) or not regions:
        return None
    roles = topology.get("roles")
    role_tokens = (
        sorted(str(value) for value in roles)
        if isinstance(roles, (list, tuple))
        else []
    )
    return "regions=" + ",".join(sorted(str(value) for value in regions)) + (
        "|roles=" + ",".join(role_tokens) if role_tokens else ""
    )


def topology_gate(
    current_context: Mapping[str, Any], memory_context: Mapping[str, Any]
) -> dict[str, Any]:
    current = topology_class(current_context)
    memory = topology_class(memory_context)
    if current is None or memory is None:
        status = "unknown"
    elif current == memory:
        status = "compatible"
    else:
        status = "incompatible"
    return {"status": status, "current": current, "memory": memory}


def temporal_eligibility(observed_at: Any, as_of: str | None) -> dict[str, Any]:
    if as_of is None:
        return {"eligible": True, "reason": "no_cutoff_requested", "observed_at": observed_at}
    cutoff = parse_timestamp(as_of)
    if observed_at is None:
        return {"eligible": False, "reason": "timestamp_missing", "observed_at": None}
    observed = parse_timestamp(str(observed_at))
    return {
        "eligible": observed < cutoff,
        "reason": "earlier_than_cutoff" if observed < cutoff else "not_earlier_than_cutoff",
        "observed_at": observed_at,
    }


def validate_feature_contract(contract: Mapping[str, Any]) -> None:
    if contract.get("schema_version") != FEATURE_CONTRACT_SCHEMA_VERSION:
        raise TraceContractError("unsupported regime feature contract schema")
    features = contract.get("features")
    if not isinstance(features, list) or not features:
        raise TraceContractError("regime feature contract requires features")
    if not isinstance(contract.get("max_distance"), (int, float)):
        raise TraceContractError("regime feature contract requires a frozen max_distance")
    for feature in features:
        if not isinstance(feature, Mapping) or not feature.get("name"):
            raise TraceContractError("each regime feature requires a name")
        scale = feature.get("scale")
        if not isinstance(scale, (int, float)) or scale <= 0:
            raise TraceContractError("each regime feature requires a positive scale")


def regime_distance(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    squared = 0.0
    weight_sum = 0.0
    used = []
    missing = []
    for feature in contract.get("features", []):
        name = str(feature["name"])
        if name not in left or name not in right:
            missing.append(name)
            continue
        center = float(feature.get("center", 0.0))
        scale = float(feature["scale"])
        weight = float(feature.get("weight", 1.0))
        left_value = transformed(float(left[name]), str(feature.get("transform") or "identity"))
        right_value = transformed(float(right[name]), str(feature.get("transform") or "identity"))
        left_scaled = (left_value - center) / scale
        right_scaled = (right_value - center) / scale
        squared += weight * (left_scaled - right_scaled) ** 2
        weight_sum += weight
        used.append(name)
    feature_count = len(contract.get("features", []))
    coverage = len(used) / feature_count if feature_count else 0.0
    minimum = float(contract.get("minimum_feature_fraction", 1.0))
    distance = math.sqrt(squared / weight_sum) if weight_sum else math.inf
    return {
        "distance": distance,
        "max_distance": float(contract["max_distance"]),
        "feature_coverage": coverage,
        "used_features": used,
        "missing_features": missing,
        "covered": coverage >= minimum and distance <= float(contract["max_distance"]),
    }


def transformed(value: float, transform: str) -> float:
    if transform == "identity":
        return value
    if transform == "log1p":
        if value < 0:
            raise TraceContractError("log1p regime feature cannot be negative")
        return math.log1p(value)
    if transform == "signed_log1p":
        return math.copysign(math.log1p(abs(value)), value)
    raise TraceContractError(f"unsupported regime feature transform: {transform}")


def candidate(
    entry: Mapping[str, Any],
    context: Mapping[str, Any],
    match_kind: str,
    similarity: float,
) -> dict[str, Any]:
    transition = entry.get("measured_transition") or {}
    return {
        "episode_id": entry.get("episode_id"),
        "diff_id": entry.get("diff_id"),
        "match_kind": match_kind,
        "similarity": similarity,
        "context_compatibility": json_value(context),
        "query_identity": json_value(entry.get("pre_state", {}).get("query_identity") or {}),
        "action": json_value(entry.get("action") or {}),
        "actual_transition": {
            "before_state_id": entry.get("pre_state", {}).get("state_id"),
            "after_state_id": entry.get("post_state", {}).get("state_id"),
            "runtime_outcome": json_value(transition.get("runtime_outcome") or {}),
            "domain_deltas": json_value(
                transition.get("structured_diff", {}).get("regime", {}).get("domain_deltas") or []
            ),
            "result_contract": json_value(
                entry.get("validation", {}).get("result_contract") or {}
            ),
        },
    }


def compact_structured_diff(value: Mapping[str, Any]) -> dict[str, Any]:
    structural = value.get("structural") or {}
    placement = value.get("placement") or {}
    resources = value.get("resources") or {}
    alignment = structural.get("operator_alignment") or {}
    task_diff = placement.get("task_placement_diff") or {}
    return {
        "schema_version": value.get("schema_version"),
        "structural": {
            "operator_alignment_summary": json_value(alignment.get("summary") or {}),
            "operator_count_deltas": json_value(
                structural.get("operator_count_deltas") or []
            ),
        },
        "data_flow": {
            "signal_deltas": json_value(
                value.get("data_flow", {}).get("signal_deltas") or []
            )
        },
        "placement": {
            "task_placement_summary": json_value(task_diff.get("summary") or {}),
            "worker_task_counts_before": json_value(
                task_diff.get("worker_task_counts_before") or {}
            ),
            "worker_task_counts_after": json_value(
                task_diff.get("worker_task_counts_after") or {}
            ),
            "signal_deltas": json_value(placement.get("signal_deltas") or []),
        },
        "resources": {
            "signal_deltas": json_value(resources.get("signal_deltas") or []),
            "matched_operator_change_count": resources.get(
                "operator_property_deltas_count",
                len(resources.get("operator_property_deltas") or []),
            ),
        },
        "outcome_context": json_value(value.get("outcome_context") or {}),
        "regime": {
            "domain_deltas": json_value(
                value.get("regime", {}).get("domain_deltas") or []
            )
        },
    }


def tier(
    tier_id: str,
    candidates: list[dict[str, Any]],
    top_k: int,
    *,
    status: str = "evaluated",
) -> dict[str, Any]:
    candidates.sort(
        key=lambda value: (
            0 if value["context_compatibility"]["status"] == "compatible" else 1,
            -float(value["similarity"]),
            str(value.get("episode_id") or ""),
        )
    )
    return {
        "tier_id": tier_id,
        "status": status,
        "candidate_count": len(candidates),
        "neighbors": candidates[:top_k],
    }


def execution_context(document: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = document.get("execution_state", {}).get("context") or {}
    context = dict(json_value(raw)) if isinstance(raw, Mapping) else {}
    snapshot = document.get("context_snapshot")
    content = snapshot.get("content") if isinstance(snapshot, Mapping) else None
    if not isinstance(content, Mapping):
        return context

    environment = content.get("environment")
    environment = environment if isinstance(environment, Mapping) else {}
    if not context.get("dataset") and isinstance(environment.get("dataset"), Mapping):
        context["dataset"] = json_value(environment["dataset"])

    topology = context.get("topology")
    topology = dict(json_value(topology)) if isinstance(topology, Mapping) else {}
    snapshot_topology = content.get("topology")
    if isinstance(snapshot_topology, Mapping):
        for key, value in snapshot_topology.items():
            topology.setdefault(str(key), json_value(value))
    nodes = topology.get("nodes")
    if isinstance(nodes, list):
        regions = sorted(
            {
                str(node.get("logical_region"))
                for node in nodes
                if isinstance(node, Mapping) and node.get("logical_region")
            }
        )
        roles = sorted(
            {
                str(node.get("node_role"))
                for node in nodes
                if isinstance(node, Mapping) and node.get("node_role")
            }
        )
        if regions:
            topology.setdefault("logical_regions", regions)
        if roles:
            topology.setdefault("roles", roles)
    if topology:
        context["topology"] = topology

    versions = context.get("versions")
    versions = dict(json_value(versions)) if isinstance(versions, Mapping) else {}
    snapshot_versions = content.get("software_versions")
    if isinstance(snapshot_versions, Mapping):
        postgres_versions: set[str] = set()
        citus_versions: set[str] = set()
        for node in snapshot_versions.values():
            if not isinstance(node, Mapping):
                continue
            postgres = node.get("server_version_num") or node.get("server_version")
            if postgres:
                postgres_versions.add(str(postgres))
            extensions = node.get("extensions")
            if not isinstance(extensions, list):
                continue
            for extension in extensions:
                if (
                    isinstance(extension, Mapping)
                    and str(extension.get("name") or "") == "citus"
                    and extension.get("version")
                ):
                    citus_versions.add(str(extension["version"]))
        if postgres_versions:
            versions.setdefault("postgresql", sorted(postgres_versions))
        if citus_versions:
            versions.setdefault("citus", sorted(citus_versions))
    if versions:
        context["versions"] = versions
    return context


def verify_trace_reference(
    diff: Mapping[str, Any], document: Mapping[str, Any], side: str
) -> None:
    expected = diff.get(side, {}).get("document_id")
    actual = document.get("document_id")
    if expected and actual and expected != actual:
        raise TraceContractError(f"{side} trace document does not match trace diff")


def normalized_relation(value: Any) -> str:
    text = str(value or "").lower()
    parts = text.rsplit("_", 1)
    return f"{parts[0]}_<shard>" if len(parts) == 2 and parts[1].isdigit() else text


def path_value(value: Mapping[str, Any], path: str) -> Any:
    current: Any = value
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return json_value(current)


def same_nonempty(left: Any, right: Any) -> bool:
    return bool(left) and bool(right) and str(left) == str(right)


def parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TraceContractError(f"invalid ISO-8601 timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise TraceContractError(f"timestamp must include a timezone: {value}")
    return parsed


def comparable_context_value(value: Any) -> Any:
    if isinstance(value, list):
        return sorted((comparable_context_value(item) for item in value), key=canonical_json)
    if isinstance(value, Mapping):
        return {
            str(key): comparable_context_value(item)
            for key, item in sorted(value.items(), key=lambda item: str(item[0]))
        }
    return value
