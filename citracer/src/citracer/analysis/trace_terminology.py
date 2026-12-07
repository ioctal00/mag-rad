"""Canonical projection vocabulary, with explicit legacy source aliases."""

FLOW_KIND_ALIASES = {
    "worker_to_region": "worker_to_coordinator",
    "worker_to_reigon": "worker_to_coordinator",
    "region_to_gac": "coordinator_to_gac",
    "worker_to_region_repartition": "worker_to_coordinator_repartition",
}

NODE_ROLE_ALIASES = {
    "regional_coordinator": "coordinator",
    "regional_coordinator_task": "coordinator_task",
}


def flow_kind(value):
    return FLOW_KIND_ALIASES.get(value, value)


def node_role(value):
    return NODE_ROLE_ALIASES.get(value, value)


def endpoint(value):
    result = dict(value or {})
    if "role" in result:
        result["role"] = node_role(result["role"])
    return result
