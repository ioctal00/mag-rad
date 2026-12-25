"""Replay task identity from a stored operator graph without rewriting the trace.

Compact traces may lack the original collector bundle. The EXPLAIN job and
the consuming Function Scans are still sufficient to identify a partition.
This check concerns only unlisted repartition tasks, not overall trace quality.
"""
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.reconstruction.repartition_tasks import (
    merge_task_identity,
    resolve_merge_tasks,
    unlisted_repartition_jobs,
)


def replay_repartition_tasks(graph: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return links per regional execution. Reject malformed ownership evidence."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    if len(nodes) != len(graph["nodes"]):
        raise ValueError("duplicate node in operator graph")
    targets = defaultdict(list)
    owners = {}
    stages = {
        (e["source"], e["target"]) for e in graph["edges"]
        if e["relation"] == "citus_internal_stage_plan"
    }
    for edge in graph["edges"]:
        relation, parent, child = edge["relation"], edge["source"], edge["target"]
        if relation == "repartition_stage_worker_execution":
            owner = edge["attributes"]["regional_execution_id"]
            if (owner, parent) not in stages or nodes[parent]["kind"] != "regional_operator":
                raise ValueError("missing repartition stage operator")
            if nodes[child]["kind"] != "worker_execution":
                raise ValueError("invalid stage worker")
        elif relation == "coordinator_task_execution":
            owner = parent
            if nodes[child]["kind"] != "coordinator_task_execution":
                raise ValueError("invalid coordinator task")
        else:
            targets[parent, relation].append(child)
            continue
        if child in owners or nodes[owner]["kind"] != "regional_execution":
            raise ValueError("ambiguous task ownership")
        owners[child] = owner
        targets[owner, relation].append(child)

    visited = set()

    def plan(key, kind):
        if key in visited or nodes[key]["kind"] != kind:
            raise ValueError("invalid or shared operator in task plan")
        visited.add(key)
        return {
            **nodes[key]["attributes"]["properties"],
            "Plans": [plan(k, kind) for k in targets[key, "plan_child"]],
        }

    result = {}
    for owner, node in nodes.items():
        if node["kind"] != "regional_execution":
            continue
        attrs = node["attributes"]
        if not attrs.get("unlisted_repartition_tasks"):
            continue
        # The parent plan embeds the internal subplan. Counting the separate
        # executed copy as another job would double the expected task count.
        root, = targets[owner, "regional_plan"]
        jobs = unlisted_repartition_jobs(plan(root, "regional_operator"))
        expected = sum(j["task_count"] for j in jobs)
        if not jobs or expected != attrs["unlisted_repartition_tasks"]:
            raise ValueError("inconsistent repartition job declaration")
        candidates, maps, local = {}, [], []
        for relation, plan_relation, kind, other in (
            ("repartition_stage_worker_execution", "actual_worker_plan", "worker", maps),
            ("coordinator_task_execution", "coordinator_task_plan", "regional", local),
        ):
            for execution in targets[owner, relation]:
                task = nodes[execution]["attributes"]
                if any(not attrs.get(k) or task.get(k) != attrs[k] for k in ("region", "global_pid")):
                    raise ValueError("task outside originating session")
                task_root, = targets[execution, plan_relation]
                identity = merge_task_identity(plan(task_root, kind + "_operator"))
                if identity is None:
                    other.append(execution)
                else:
                    candidates[execution] = identity
        resolved, issues = resolve_merge_tasks(jobs, candidates.items())
        result[owner] = {
            "region": attrs["region"],
            "expected": expected,
            "expected_maps": sum(sum(j["map_task_counts"]) for j in jobs),
            "resolved": resolved,
            "unresolved": sorted(set(candidates) - set(resolved)),
            "map_candidates": sorted(maps),
            "other_local": sorted(local),
            "issues": issues,
        }
    return result
