from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from citracer.core.model import GraphBuilder, TraceContractError, canonical_json, digest
from citracer.core.plan_rows import plan_row_measurement

TASK_ID_KEYS = ("Task ID", "task_id", "TaskId", "taskId")
SHARD_ID_KEYS = ("Shard ID", "shard_id", "ShardId", "shardId")
WORKER_KEYS = ("Node", "Worker", "Worker Node", "worker", "worker_node", "node")
TASK_SQL_KEYS = ("Query", "query", "query_text", "Task Query", "task_sql")


def correlation_sql_hash(value: str) -> str:
    """Hash exact SQL after removing only transport-level trailing syntax."""
    normalized = value.rstrip()
    if normalized.endswith(";"):
        normalized = normalized[:-1].rstrip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def remote_sql_hashes(value: Any) -> set[str]:
    """Return exact hashes for SQL statements sent across GAC FDW boundaries."""
    result: set[str] = set()

    def visit(nested: Any) -> None:
        if isinstance(nested, Mapping):
            for key, item in nested.items():
                if str(key).lower().replace("_", " ") == "remote sql" and isinstance(
                    item, str
                ):
                    result.add(correlation_sql_hash(item))
                else:
                    visit(item)
        elif isinstance(nested, list):
            for item in nested:
                visit(item)

    visit(value)
    return result


def plan_root(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        plan = value.get("Plan")
        if isinstance(plan, Mapping):
            return plan
        if "Node Type" in value:
            return value
    if isinstance(value, list) and len(value) == 1:
        return plan_root(value[0])
    return None


def add_plan(
    graph: GraphBuilder,
    root: Mapping[str, Any],
    *,
    kind: str,
    scope: str,
    evidence_artifact_id: str | None = None,
) -> tuple[str, dict[tuple[int, ...], str]]:
    operator_ids: dict[tuple[int, ...], str] = {}

    def visit(operator: Mapping[str, Any], path: tuple[int, ...]) -> str:
        properties = {
            str(key): canonicalize_plan_property(str(key), value)
            for key, value in operator.items()
            if key not in {"Plans", "Tasks", "Remote Plan", "remote_plan"}
        }
        node_id = graph.add_node(
            kind,
            f"{scope}:{'.'.join(map(str, path)) or 'root'}",
            {
                "plan_path": list(path),
                "properties": properties,
                "evidence_artifact_id": evidence_artifact_id,
            },
        )
        operator_ids[path] = node_id
        children = operator.get("Plans")
        if isinstance(children, list):
            for child_index, child in enumerate(children):
                if not isinstance(child, Mapping):
                    continue
                child_id = visit(child, (*path, child_index))
                graph.add_edge(
                    node_id,
                    child_id,
                    "plan_child",
                    {
                        "child_index": child_index,
                        "data_flow": plan_child_data_flow(child),
                    },
                )
        return node_id

    return visit(root, ()), operator_ids


def plan_child_data_flow(child: Mapping[str, Any]) -> dict[str, Any]:
    """Describe a local operator boundary without inventing byte telemetry."""
    rows = plan_row_measurement(child)
    exact_source = rows.get("effective_rows_source") == "citracer_exact_instrumentation"
    return {
        "direction": "child_to_parent",
        "rows": {
            **rows,
            "value": rows.get("effective_rows_total"),
            "unit": "rows",
            "measurement_kind": "observed" if exact_source else "derived",
            "source": (
                "citracer_exact_instrumentation"
                if exact_source
                else "explain_analyze_actual_rows_and_loops"
            ),
        },
        "bytes": {
            "availability": "unsupported",
            "value": None,
            "unit": "bytes",
            "reason_code": "postgres_executor_has_no_operator_edge_byte_counter",
            "measurement_kind": "observed",
            "source": "postgresql_executor",
        },
    }


def task_scopes(
    value: Any, path: tuple[int, ...] = (), *, embedded: bool = False
) -> Iterator[tuple[Mapping[str, Any], tuple[int, ...]]]:
    """Walk coordinator EXPLAIN metadata once per occurrence, including embedded jobs.

    An embedded PlannedStmt belongs to its enclosing distributed operator. Its
    child indexes do not address operators of the outer PostgreSQL plan. A task
    record and its Remote Plan describe the task itself, not new coordinator jobs.
    """
    if isinstance(value, list):
        for item in value:
            yield from task_scopes(item, path, embedded=embedded)
    elif isinstance(value, Mapping):
        yield value, path
        children = value.get("Plans")
        if isinstance(children, list):
            for index, child in enumerate(children):
                yield from task_scopes(child, path if embedded else (*path, index), embedded=embedded)
        for key, nested in value.items():
            if key not in {"Plans", "Tasks", "Remote Plan", "remote_plan"} and isinstance(nested, (Mapping, list)):
                yield from task_scopes(nested, path, embedded=True)


def declared_task_counts(
    root: Any, *, unlisted_repartition_only: bool = False,
) -> Iterator[tuple[tuple[int, ...], int]]:
    for scope, owner_path in task_scopes(root):
        distributed = scope.get("Distributed Query")
        job = distributed.get("Job") if isinstance(distributed, Mapping) else None
        if isinstance(job, Mapping):
            try:
                count = int(job.get("Task Count"))
            except (TypeError, ValueError):
                continue
            if unlisted_repartition_only:
                shown = str(job.get("Tasks Shown", "")).lower().replace("-", "")
                if "not supported for repartition" not in shown:
                    continue
                listed = job.get("Tasks")
                if isinstance(listed, list):
                    count -= sum(isinstance(task, Mapping) for task in listed)
            if count > 0:
                yield owner_path, count


def planned_task_count(root: Any) -> int:
    """Count declared tasks even when Citus only lists a sample in Tasks."""
    return sum(count for _, count in declared_task_counts(root))


def distributed_subplans(root: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Find Citus pre-execution stages, including scans below Sort/Aggregate.

    Only descend through the local operator tree. Remote Plan and PlannedStmt
    are descriptions of other plans, not additional owners of these stages.
    """
    distributed = root.get("Distributed Query")
    entries = distributed.get("Subplans") if isinstance(distributed, Mapping) else None
    result = [s for s in entries if isinstance(s, Mapping)] if isinstance(entries, list) else []
    children = root.get("Plans")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, Mapping):
                result.extend(distributed_subplans(child))
    return result


def task_instances(root: Mapping[str, Any]) -> list[tuple[int, Mapping[str, Any], tuple[int, ...]]]:
    discovered: list[tuple[Mapping[str, Any], tuple[int, ...]]] = []
    for scope, owner_path in task_scopes(root):
        tasks = scope.get("Tasks")
        if isinstance(tasks, list):
            discovered.extend((task, owner_path) for task in tasks if isinstance(task, Mapping))
    ordered = sorted(discovered, key=lambda item: canonical_json(item[0]))
    return [(index, task, owner_path) for index, (task, owner_path) in enumerate(ordered)]


def task_identity(task: Mapping[str, Any], query_hash: str, ordinal: int) -> str:
    task_id = first_text(task, TASK_ID_KEYS)
    shard_id = first_text(task, SHARD_ID_KEYS)
    worker = first_text(task, WORKER_KEYS)
    if task_id or shard_id or worker or query_hash:
        return canonical_json([task_id, shard_id, worker, query_hash])
    return f"anonymous:{digest(canonical_json(task))}:{ordinal}"


def first_text(record: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def required_text(
    record: Mapping[str, Any], key: str, *, aliases: tuple[str, ...] = ()
) -> str:
    value = first_text(record, (key, *aliases))
    if not value:
        raise TraceContractError(f"record is missing required {key!r}")
    return value


def record_list(value: Any, name: str) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        raise TraceContractError(f"{name} must be a list")
    if not all(isinstance(record, Mapping) for record in value):
        raise TraceContractError(f"every {name} item must be an object")
    return list(value)


def canonicalize_plan_property(key: str, value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(nested_key): canonicalize_plan_property(str(nested_key), nested_value)
            for nested_key, nested_value in value.items()
            if str(nested_key) not in {"Tasks", "Remote Plan", "remote_plan"}
        }
    if isinstance(value, list):
        nested = [canonicalize_plan_property("", item) for item in value]
        return sorted(nested, key=canonical_json) if key.lower() == "tasks" else nested
    return value
