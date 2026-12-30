"""Task identity for Citus repartition join tasks that EXPLAIN does not list.

Citus 14 reports ``Task Count`` for a repartition job but omits the task list
("not supported for re-partition queries"). Each such task still leaves an
exact identity in its own executed plan. ``CreateMergeTaskList`` makes one
merge task per partition id, the join task reads that partition from every
dependent job (``JoinPrunable`` pairs only equal partition ids), and the read
names every map fragment ``repartition_<job>_<map task>_<partition>``
(``PartitionResultName``). The pair (dependent job ids, partition id)
therefore identifies one task of one job without a Citus task id.

A partition is resolved only when exactly one execution of the owning regional
statement reads it, the dependent job ids and per-job map counts agree with
the EXPLAIN job, and no other job of the statement could own the same reads.
Anything else stays unresolved; the hidden task count is never filled in.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from citracer.reconstruction.plans import task_scopes

IDENTITY_SOURCE = "citus_repartition_result_ids"
_RESULT_ID = re.compile(r"\brepartition_(\d+)_(\d+)_(\d+)\b", re.I)
_READER = re.compile(r'^\s*(?:(?:"pg_catalog"|pg_catalog)\.)?"?read_intermediate_results"?\s*\(', re.I)


def unlisted_repartition_jobs(root: Any) -> list[dict[str, Any]]:
    """EXPLAIN repartition jobs whose tasks Citus did not list individually."""
    jobs = []
    for scope, _path in task_scopes(root):
        distributed = scope.get("Distributed Query")
        job = distributed.get("Job") if isinstance(distributed, Mapping) else None
        if not isinstance(job, Mapping):
            continue
        shown = str(job.get("Tasks Shown", "")).lower().replace("-", "")
        if "not supported for repartition" not in shown:
            continue
        try:
            task_count = int(job.get("Task Count"))
        except (TypeError, ValueError):
            continue
        listed = job.get("Tasks")
        if isinstance(listed, list) and any(isinstance(task, Mapping) for task in listed):
            # A partially listed job has task ids; it is not resolved here.
            continue
        dependent = [
            item for item in job.get("Dependent Jobs") or [] if isinstance(item, Mapping)
        ]
        map_counts = [_positive(item.get("Map Task Count")) for item in dependent]
        if task_count <= 0 or not dependent or None in map_counts:
            continue
        jobs.append({"task_count": task_count, "map_task_counts": sorted(map_counts)})
    return jobs


def merge_task_identity(root: Any) -> dict[str, Any] | None:
    """Partition identity of a plan that reads repartitioned results, if unique."""
    maps_by_job: dict[str, set[int]] = defaultdict(set)
    partitions: set[int] = set()
    for call in _intermediate_reads(root):
        for match in _RESULT_ID.finditer(call):
            maps_by_job[match[1]].add(int(match[2]))
            partitions.add(int(match[3]))
    if len(partitions) != 1:
        return None
    jobs = sorted(maps_by_job, key=int)
    return {
        "dependent_job_ids": jobs,
        "destination_partition_id": next(iter(partitions)),
        "map_task_counts": [len(maps_by_job[job]) for job in jobs],
        "identity_source": IDENTITY_SOURCE,
    }


def resolve_merge_tasks(
    jobs: list[Mapping[str, Any]],
    candidates: Iterable[tuple[str, Mapping[str, Any]]],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Map execution ids to resolved task identities for one regional statement.

    Returns ``{execution_id: task_key}`` for resolved executions and issues
    for evidence that could not be resolved.
    """
    groups: dict[tuple[str, ...], list[tuple[str, Mapping[str, Any]]]] = defaultdict(list)
    for execution_id, identity in candidates:
        groups[tuple(identity["dependent_job_ids"])].append((execution_id, identity))
    # Per-job map counts must equal the EXPLAIN Dependent Jobs, which also
    # fixes the number of dependent jobs.
    eligible = {
        index: [
            key for key, members in groups.items()
            if all(
                sorted(identity["map_task_counts"]) == job["map_task_counts"]
                for _, identity in members
            )
        ]
        for index, job in enumerate(jobs)
    }
    claims = Counter(key for keys in eligible.values() for key in keys)
    resolved: dict[str, str] = {}
    issues: list[dict[str, Any]] = []
    for index, job in enumerate(jobs):
        keys = eligible[index]
        if len(keys) != 1 or claims[keys[0]] != 1:
            issues.append({
                "code": "repartition_task_partition_owner_not_unique",
                "task_count": job["task_count"],
                "candidate_dependent_job_sets": [list(key) for key in sorted(keys)],
            })
            continue
        members = groups[keys[0]]
        by_partition = Counter(
            identity["destination_partition_id"] for _, identity in members
        )
        if len(by_partition) > job["task_count"]:
            issues.append({
                "code": "repartition_task_partitions_exceed_task_count",
                "task_count": job["task_count"],
                "observed_partition_count": len(by_partition),
                "dependent_job_ids": list(keys[0]),
            })
            continue
        repeated = sorted(p for p, count in by_partition.items() if count > 1)
        if repeated:
            issues.append({
                "code": "repartition_task_partition_observed_more_than_once",
                "dependent_job_ids": list(keys[0]),
                "destination_partition_ids": repeated,
            })
        for execution_id, identity in members:
            partition = identity["destination_partition_id"]
            if by_partition[partition] == 1:
                resolved[execution_id] = (
                    f"{'+'.join(keys[0])}:{partition}"
                )
    return resolved, issues


def _intermediate_reads(value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        call = value.get("Function Call")
        if (
            isinstance(call, str)
            and _READER.match(call)
            and value.get("Function Name", "read_intermediate_results") == "read_intermediate_results"
        ):
            yield call
        for key, nested in value.items():
            if key not in {"Remote Plan", "remote_plan"}:
                yield from _intermediate_reads(nested)
    elif isinstance(value, list):
        for item in value:
            yield from _intermediate_reads(item)


def _positive(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
