from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class CorrelationMatch:
    left_id: str
    right_id: str
    score: int


@dataclass(frozen=True)
class CorrelationResolution:
    matches: tuple[CorrelationMatch, ...]
    ambiguous: Mapping[str, tuple[str, ...]]
    unmatched: tuple[str, ...]


def resolve_bipartite(
    candidate_scores: Mapping[str, Mapping[str, int]],
    *,
    exhaustive_component_limit: int = 10,
) -> CorrelationResolution:
    """Resolve only one-to-one associations proven unique by the candidate graph.

    Keys on the outer mapping are captured executions (right side). Inner keys are
    expected tasks (left side). Wall-clock proximity is deliberately absent.
    """
    original = {
        str(right): {str(left): int(score) for left, score in scores.items()}
        for right, scores in candidate_scores.items()
    }
    remaining = {right: dict(scores) for right, scores in original.items() if scores}
    matches: list[CorrelationMatch] = []
    ambiguous: dict[str, tuple[str, ...]] = {}
    unmatched = {right for right, scores in original.items() if not scores}
    used_left: set[str] = set()

    while True:
        singleton_by_left: dict[str, list[str]] = defaultdict(list)
        for right, scores in remaining.items():
            available = [left for left in scores if left not in used_left]
            if len(available) == 1:
                singleton_by_left[available[0]].append(right)
        forced = [
            (left, rights[0])
            for left, rights in singleton_by_left.items()
            if len(rights) == 1
        ]
        if not forced:
            break
        for left, right in sorted(forced):
            if right not in remaining or left in used_left:
                continue
            matches.append(CorrelationMatch(left, right, remaining[right][left]))
            used_left.add(left)
            remaining.pop(right, None)
        prune_used_left(remaining, used_left)

    prune_used_left(remaining, used_left)
    for right in [right for right, scores in remaining.items() if not scores]:
        ambiguous[right] = tuple(sorted(original[right]))
        remaining.pop(right)

    for rights, lefts in connected_components(remaining):
        if len(rights) > exhaustive_component_limit:
            for right in rights:
                ambiguous[right] = tuple(sorted(remaining[right]))
            continue
        optimal, unique = unique_optimal_matching(rights, remaining)
        if not unique:
            for right in rights:
                ambiguous[right] = tuple(sorted(remaining[right]))
            continue
        matched_rights = set()
        for right, left in optimal.items():
            if left is None:
                continue
            matches.append(CorrelationMatch(left, right, remaining[right][left]))
            matched_rights.add(right)
        for right in set(rights) - matched_rights:
            ambiguous[right] = tuple(sorted(remaining[right]))

    return CorrelationResolution(
        matches=tuple(sorted(matches, key=lambda item: (item.right_id, item.left_id))),
        ambiguous=dict(sorted(ambiguous.items())),
        unmatched=tuple(sorted(unmatched)),
    )


def prune_used_left(
    remaining: dict[str, dict[str, int]], used_left: set[str]
) -> None:
    for scores in remaining.values():
        for left in used_left:
            scores.pop(left, None)


def connected_components(
    candidates: Mapping[str, Mapping[str, int]],
) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    left_to_right: dict[str, set[str]] = defaultdict(set)
    for right, scores in candidates.items():
        for left in scores:
            left_to_right[left].add(right)

    unseen = set(candidates)
    components = []
    while unseen:
        root = min(unseen)
        queue = deque([("right", root)])
        rights: set[str] = set()
        lefts: set[str] = set()
        while queue:
            side, node = queue.popleft()
            if side == "right":
                if node in rights:
                    continue
                rights.add(node)
                unseen.discard(node)
                queue.extend(("left", left) for left in candidates[node])
            else:
                if node in lefts:
                    continue
                lefts.add(node)
                queue.extend(("right", right) for right in left_to_right[node])
        components.append((tuple(sorted(rights)), tuple(sorted(lefts))))
    return components


def unique_optimal_matching(
    rights: tuple[str, ...], candidates: Mapping[str, Mapping[str, int]]
) -> tuple[dict[str, str | None], bool]:
    ordered = tuple(sorted(rights, key=lambda right: (len(candidates[right]), right)))
    best_objective = (-1, -1)
    best: dict[str, str | None] = {}
    best_count = 0

    def visit(
        index: int,
        used: set[str],
        current: dict[str, str | None],
        count: int,
        score: int,
    ) -> None:
        nonlocal best_objective, best, best_count
        if index == len(ordered):
            objective = (count, score)
            if objective > best_objective:
                best_objective = objective
                best = dict(current)
                best_count = 1
            elif objective == best_objective and current != best:
                best_count += 1
            return
        right = ordered[index]
        current[right] = None
        visit(index + 1, used, current, count, score)
        for left, edge_score in sorted(
            candidates[right].items(), key=lambda item: (-item[1], item[0])
        ):
            if left in used:
                continue
            current[right] = left
            used.add(left)
            visit(index + 1, used, current, count + 1, score + edge_score)
            used.remove(left)
        current.pop(right, None)

    visit(0, set(), {}, 0, 0)
    return best, best_count == 1
