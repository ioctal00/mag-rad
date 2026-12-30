"""Resolve captured FDW branch endpoints against captured coordinator identities."""
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit


def fdw_branch_regions(
    observation: Mapping[str, Any], nodes: Iterable[Mapping[str, Any]],
) -> dict[str, str]:
    endpoints: dict[tuple[str, int], set[str]] = defaultdict(set)
    for node in nodes:
        if node.get("node_role") not in {"regional", "coordinator"}:
            continue
        endpoint = str(node.get("database_endpoint") or "")
        region = str(node.get("logical_region") or "")
        if not endpoint or not region:
            continue
        try:
            address = urlsplit("//" + endpoint)
            if address.hostname:
                endpoints[(address.hostname.lower(), address.port or 5432)].add(region)
        except ValueError:
            continue
    candidates: dict[str, set[str]] = defaultdict(set)
    for branch in observation.get("fdw_branches") or []:
        if not isinstance(branch, Mapping) or not branch.get("branch_id"):
            continue
        identity = str(branch["branch_id"])
        if not branch.get("remote_address") and branch.get("remote_port") is None:
            continue
        try:
            key = (str(branch.get("remote_address") or "").lower(), int(branch.get("remote_port")))
        except (TypeError, ValueError):
            candidates[identity].add("")
            continue
        candidates[identity].update(endpoints.get(key) or {""})
    # An observed but unresolved branch suppresses name-based guessing.
    return {key: next(iter(values)) if len(values) == 1 else ""
            for key, values in candidates.items()}
