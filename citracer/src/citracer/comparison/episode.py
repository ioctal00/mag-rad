from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from citracer.analysis.accounting import build_execution_account
from citracer.core.model import TraceContractError, digest, json_value

EXECUTION_EPISODE_SCHEMA = "citracer-execution-episode"


def build_execution_episode(
    entries: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
    manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build ordered execution states whose members are repeated captures."""
    if not entries:
        raise TraceContractError("an execution episode requires at least one trace")
    manifest = manifest or {}

    state_specs = manifest_state_specs(manifest)
    state_order: list[str] = list(state_specs)
    executions_by_state: dict[str, list[dict[str, Any]]] = {
        state_id: [] for state_id in state_order
    }
    execution_ids: set[str] = set()
    all_executions: list[dict[str, Any]] = []

    for episode_sequence, (document, metadata) in enumerate(entries):
        identity = query_identity(document, metadata)
        trace_token = trace_token_of(document)
        execution_id = str(
            metadata.get("execution_id")
            or identity.get("query_variant_id")
            or trace_token
            or f"execution-{episode_sequence + 1}"
        )
        if execution_id in execution_ids:
            raise TraceContractError(f"duplicate episode execution_id: {execution_id}")
        execution_ids.add(execution_id)

        state_id = str(metadata.get("state_id") or execution_id)
        if state_id not in executions_by_state:
            executions_by_state[state_id] = []
            state_order.append(state_id)
        trace_ref = metadata.get("trace_ref")
        execution = {
            "sequence": len(executions_by_state[state_id]),
            "episode_sequence": episode_sequence,
            "state_id": state_id,
            "execution_id": execution_id,
            "label": metadata.get("label"),
            "trace_token": trace_token,
            "trace_ref": trace_ref,
            "query_identity": identity,
            "account": build_execution_account(
                document,
                trace_ref=str(trace_ref) if trace_ref is not None else None,
            ),
        }
        executions_by_state[state_id].append(execution)
        all_executions.append(execution)

    empty_states = [
        state_id for state_id in state_order if not executions_by_state[state_id]
    ]
    if empty_states:
        raise TraceContractError(
            "episode states must contain at least one execution: "
            + ", ".join(empty_states)
        )

    states = [
        {
            "sequence": sequence,
            "state_id": state_id,
            "label": mapping(state_specs.get(state_id)).get("label"),
            "execution_count": len(executions_by_state[state_id]),
            "executions": executions_by_state[state_id],
        }
        for sequence, state_id in enumerate(state_order)
    ]
    logical_question_id = resolve_logical_question_id(all_executions, manifest)
    transitions = build_transitions(states, manifest)
    episode = {
        "schema": EXECUTION_EPISODE_SCHEMA,
        "contract_status": "evolving",
        "episode_id": manifest.get("episode_id"),
        "label": manifest.get("label"),
        "logical_question_id": logical_question_id,
        "state_count": len(states),
        "execution_count": len(all_executions),
        "states": states,
        "transitions": transitions,
        "identity_policy": {
            "same_sql": "normalized_sql_hash",
            "rewritten_sql": "shared explicit logical_question_id",
            "state_ordering": "manifest state order",
            "repetition_ordering": "manifest execution order within state",
        },
    }
    if not episode["episode_id"]:
        episode["episode_id"] = f"episode:{digest(episode)}"
    return episode


def manifest_state_specs(manifest: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    values = manifest.get("states")
    if values is None:
        return {}
    if not isinstance(values, list) or not values:
        raise TraceContractError("episode manifest states must be a non-empty list")
    result: dict[str, Mapping[str, Any]] = {}
    for index, value in enumerate(values):
        if not isinstance(value, Mapping) or not value.get("state_id"):
            raise TraceContractError(
                f"episode manifest state {index} must contain state_id"
            )
        state_id = str(value["state_id"])
        if state_id in result:
            raise TraceContractError(f"duplicate episode state_id: {state_id}")
        result[state_id] = value
    return result


def query_identity(
    document: Mapping[str, Any], metadata: Mapping[str, Any]
) -> dict[str, Any]:
    snapshot = mapping(document.get("canonical_snapshot"))
    recorded = mapping(mapping(snapshot.get("identity")).get("query"))
    override = mapping(metadata.get("query_identity"))
    identity = {**json_value(recorded), **json_value(override)}
    for key in (
        "logical_question_id",
        "normalized_sql_hash",
        "query_variant_id",
    ):
        if metadata.get(key) is not None:
            identity[key] = metadata[key]
    return identity


def resolve_logical_question_id(
    executions: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any]
) -> str:
    declared = manifest.get("logical_question_id")
    identities = [mapping(item.get("query_identity")) for item in executions]
    hashes = {
        str(identity["normalized_sql_hash"])
        for identity in identities
        if identity.get("normalized_sql_hash")
    }
    recorded_questions = {
        str(identity["logical_question_id"])
        for identity in identities
        if identity.get("logical_question_id")
    }

    if declared:
        return str(declared)
    if len(recorded_questions) == 1:
        return next(iter(recorded_questions))
    if len(hashes) == 1:
        return f"sql:{next(iter(hashes))}"
    if len(recorded_questions) > 1:
        raise TraceContractError(
            "episode traces have conflicting logical_question_id values; "
            "declare one in the episode manifest"
        )
    if len(hashes) > 1:
        raise TraceContractError(
            "episode contains rewritten SQL; a shared logical_question_id is required"
        )
    raise TraceContractError(
        "episode identity is unavailable; provide normalized SQL hashes or a "
        "logical_question_id"
    )


def build_transitions(
    states: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any]
) -> list[dict[str, Any]]:
    declared_by_pair = {}
    valid_pairs = {
        (str(before["state_id"]), str(after["state_id"]))
        for before, after in zip(states, states[1:], strict=False)
    }
    for item in manifest.get("transitions", []):
        if not isinstance(item, Mapping):
            raise TraceContractError("episode transitions must be objects")
        key = (str(item.get("from")), str(item.get("to")))
        if key not in valid_pairs:
            raise TraceContractError(
                f"declared transition {key[0]!r} -> {key[1]!r} is not an "
                "adjacent state pair"
            )
        declared_by_pair[key] = item.get("declared_action")

    transitions = []
    for before, after in zip(states, states[1:], strict=False):
        key = (str(before["state_id"]), str(after["state_id"]))
        transitions.append(
            {
                "sequence": len(transitions),
                "from_state_id": key[0],
                "to_state_id": key[1],
                "declared_action": json_value(declared_by_pair.get(key)),
            }
        )
    return transitions


def transition_path_between(
    episode: Mapping[str, Any], before_state_id: str, after_state_id: str
) -> dict[str, Any]:
    """Return the adjacent episode transitions traversed by one pairwise diff."""
    states = [
        state for state in episode.get("states", []) if isinstance(state, Mapping)
    ]
    positions = {
        str(state.get("state_id")): int(state.get("sequence", index))
        for index, state in enumerate(states)
    }
    if before_state_id not in positions or after_state_id not in positions:
        raise TraceContractError("episode comparison references an unknown state")

    before_position = positions[before_state_id]
    after_position = positions[after_state_id]
    if before_position == after_position:
        return {
            "direction": "same_state",
            "transition_count": 0,
            "intermediate_state_ids": [],
            "transitions": [],
        }

    direction = "forward" if before_position < after_position else "reverse"
    low, high = sorted((before_position, after_position))
    transitions_by_pair = {
        (str(item.get("from_state_id")), str(item.get("to_state_id"))): item
        for item in episode.get("transitions", [])
        if isinstance(item, Mapping)
    }
    traversed = []
    for left, right in zip(
        states[low:high], states[low + 1 : high + 1], strict=False
    ):
        key = (str(left.get("state_id")), str(right.get("state_id")))
        transition = transitions_by_pair.get(key)
        if transition is None:
            raise TraceContractError(
                f"episode transition path is incomplete at {key[0]!r} -> {key[1]!r}"
            )
        traversed.append(
            {
                **json_value(transition),
                "traversal_direction": direction,
            }
        )
    if direction == "reverse":
        traversed.reverse()

    intermediate = [
        str(state.get("state_id")) for state in states[low + 1 : high]
    ]
    if direction == "reverse":
        intermediate.reverse()
    return {
        "direction": direction,
        "transition_count": len(traversed),
        "intermediate_state_ids": intermediate,
        "transitions": traversed,
    }


def transition_action(
    episode: Mapping[str, Any], before_state_id: str, after_state_id: str
) -> Any:
    """Return an action only for one directly declared forward transition."""
    path = transition_path_between(episode, before_state_id, after_state_id)
    if path["direction"] != "forward" or path["transition_count"] != 1:
        return None
    return json_value(path["transitions"][0].get("declared_action"))


def trace_token_of(document: Mapping[str, Any]) -> Any:
    snapshot = mapping(document.get("canonical_snapshot"))
    return mapping(snapshot.get("identity")).get("trace_token") or document.get(
        "trace_token"
    )


def episode_executions(episode: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    for state in episode.get("states", []):
        if not isinstance(state, Mapping):
            continue
        for execution in state.get("executions", []):
            if isinstance(execution, Mapping):
                yield execution


def execution_by_reference(
    episode: Mapping[str, Any], reference: str
) -> Mapping[str, Any]:
    matches = []
    for execution in episode_executions(episode):
        identity = mapping(execution.get("query_identity"))
        candidates = {
            str(value)
            for value in (
                execution.get("execution_id"),
                execution.get("trace_token"),
                identity.get("query_variant_id"),
                execution.get("episode_sequence"),
            )
            if value is not None
        }
        if reference in candidates:
            matches.append(execution)
    if len(matches) != 1:
        raise TraceContractError(
            f"episode reference {reference!r} matched {len(matches)} executions"
        )
    return matches[0]


def state_by_reference(
    episode: Mapping[str, Any], reference: str
) -> Mapping[str, Any]:
    matches = []
    for state in episode.get("states", []):
        if not isinstance(state, Mapping):
            continue
        candidates = {
            str(value)
            for value in (
                state.get("state_id"),
                state.get("sequence"),
                state.get("label"),
            )
            if value is not None
        }
        if reference in candidates:
            matches.append(state)
    if len(matches) != 1:
        raise TraceContractError(
            f"episode state reference {reference!r} matched {len(matches)} states"
        )
    return matches[0]


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
