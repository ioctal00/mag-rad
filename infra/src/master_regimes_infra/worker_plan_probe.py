from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

AUTO_EXPLAIN_SETTINGS = {
    "session_preload_libraries": "auto_explain",
    "auto_explain.log_min_duration": "0",
    "auto_explain.log_analyze": "on",
    "auto_explain.log_format": "json",
    "auto_explain.log_verbose": "on",
    "auto_explain.log_buffers": "on",
    "auto_explain.log_nested_statements": "on",
    "auto_explain.log_timing": "off",
    "citus.explain_all_tasks": "on",
}
WORKER_APPLICATION_RE = re.compile(r"^citus_internal gpid=(?P<global_pid>\d+)$")
LOG_PID_RE = re.compile(r"\[(?P<pid>\d+)\]")
LOG_APPLICATION_RE = re.compile(r"\[app=(?P<application_name>[^]]*)\]")
PLAN_MARKER_RE = re.compile(r"duration:\s+(?P<duration_ms>[\d.]+)\s+ms\s+plan:\s*$")
LOG_EPOCH_RE = re.compile(r"\[epoch=(?P<epoch>\d+(?:\.\d+)?)\]")
TRACE_LOG_LINE_PREFIX = "%m [epoch=%n] [%p] [app=%a] "
TASK_QUERY_KEYS = ("Query", "query", "query_text", "Task Query", "task_sql")


@dataclass(frozen=True)
class InventoryHost:
    name: str
    address: str
    logical_region: str
    database_address: str = ""


@dataclass(frozen=True)
class WorkerActivity:
    host: str
    region: str
    sampled_at_unix: float
    pid: int
    global_pid: int
    query_id: int | None
    user_name: str
    state: str
    query: str
    query_started_at_unix: float | None = None


@dataclass(frozen=True)
class RegionalActivity:
    host: str
    region: str
    sampled_at_unix: float
    pid: int
    global_pid: int
    application_name: str
    query_id: int | None
    user_name: str
    state: str
    query: str
    query_started_at_unix: float | None = None


def sql_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def load_inventory_hosts(
    inventory_path: Path,
    *,
    group: str,
    regions: Iterable[str] = (),
) -> list[InventoryHost]:
    data = json.loads(inventory_path.read_text(encoding="utf-8"))
    raw_hosts = data["all"]["children"].get(group, {}).get("hosts", {})
    allowed = {region.strip().lower() for region in regions if region.strip()}
    host_field = os.environ.get("MASTER_REGIMES_SSH_HOST_FIELD", "ansible_host").strip()
    hosts: list[InventoryHost] = []
    for name, values in sorted(raw_hosts.items()):
        region = str(values.get("logical_region") or name.split("-", 1)[0]).lower()
        if allowed and region not in allowed:
            continue
        address = str(values.get(host_field) or values.get("ansible_host") or "").strip()
        if not address:
            raise ValueError(f"Inventory host {name!r} has no SSH address")
        hosts.append(
            InventoryHost(
                name=name,
                address=address,
                logical_region=region,
                database_address=str(values.get("private_ip") or address).strip(),
            )
        )
    if not hosts:
        region_text = ", ".join(sorted(allowed)) or "all"
        raise ValueError(f"No hosts in inventory group {group!r} for regions: {region_text}")
    return hosts


def settings_snapshot_sql(*, role: str, database: str) -> str:
    keys = ", ".join(sql_literal(key) for key in AUTO_EXPLAIN_SETTINGS)
    return f"""
SELECT COALESCE(jsonb_object_agg(setting_name, setting_value), '{{}}'::jsonb)::text
FROM (
  SELECT split_part(setting, '=', 1) AS setting_name,
         substr(setting, strpos(setting, '=') + 1) AS setting_value
  FROM pg_db_role_setting s
  JOIN pg_roles r ON r.oid = s.setrole
  JOIN pg_database d ON d.oid = s.setdatabase
  CROSS JOIN LATERAL unnest(s.setconfig) AS setting
  WHERE r.rolname = {sql_literal(role)}
    AND d.datname = {sql_literal(database)}
    AND split_part(setting, '=', 1) IN ({keys})
) settings;
""".strip()


def active_role_sessions_sql(*, role: str) -> str:
    return f"""
SELECT count(*)
FROM pg_stat_activity
WHERE usename = {sql_literal(role)}
  AND state <> 'idle'
  AND pid <> pg_backend_pid();
""".strip()


def capture_settings(*, operator_timing: bool = False) -> dict[str, str]:
    return {
        **AUTO_EXPLAIN_SETTINGS,
        "auto_explain.log_timing": "on" if operator_timing else "off",
    }


def operator_metric_coverage(plans: Iterable[dict[str, Any]], metric: str) -> dict[str, int | str]:
    operator_count = 0
    observed_count = 0
    for document in plans:
        root = document.get("Plan") if isinstance(document, dict) else None
        stack = [root] if isinstance(root, dict) else []
        while stack:
            node = stack.pop()
            operator_count += 1
            if node.get(metric) is not None:
                observed_count += 1
            children = node.get("Plans")
            if isinstance(children, list):
                stack.extend(child for child in children if isinstance(child, dict))
    if not operator_count or not observed_count:
        status = "unavailable"
    elif observed_count == operator_count:
        status = "complete"
    else:
        status = "partial"
    return {
        "metric": metric,
        "observed_operator_count": observed_count,
        "operator_count": operator_count,
        "status": status,
    }


def apply_settings_sql(*, role: str, database: str, operator_timing: bool = False) -> str:
    role_name = sql_identifier(role)
    database_name = sql_identifier(database)
    return "\n".join(
        f"ALTER ROLE {role_name} IN DATABASE {database_name} SET {key} = {sql_literal(value)};"
        for key, value in capture_settings(operator_timing=operator_timing).items()
    )


def log_line_prefix_snapshot_sql() -> str:
    return "SHOW log_line_prefix;"


def log_line_prefix_provenance_sql() -> str:
    return """
SELECT jsonb_build_object(
         'setting', setting,
         'source', source,
         'sourcefile', sourcefile
       )::text
FROM pg_settings
WHERE name = 'log_line_prefix';
""".strip()


def set_trace_log_line_prefix_sql() -> str:
    return (
        f"ALTER SYSTEM SET log_line_prefix = {sql_literal(TRACE_LOG_LINE_PREFIX)};\n"
        "SELECT pg_reload_conf();"
    )


def restore_log_line_prefix_sql(
    previous: str,
    *,
    sourcefile: str | None = None,
) -> str:
    if sourcefile and sourcefile.endswith("postgresql.auto.conf"):
        restore = f"ALTER SYSTEM SET log_line_prefix = {sql_literal(previous)};"
    else:
        restore = "ALTER SYSTEM RESET log_line_prefix;"
    return restore + "\nSELECT pg_reload_conf();"


def restore_settings_sql(
    *,
    role: str,
    database: str,
    previous: dict[str, str],
) -> str:
    unknown = set(previous) - set(AUTO_EXPLAIN_SETTINGS)
    if unknown:
        raise ValueError(f"Refusing to restore unknown settings: {sorted(unknown)}")
    role_name = sql_identifier(role)
    database_name = sql_identifier(database)
    statements: list[str] = []
    for key in AUTO_EXPLAIN_SETTINGS:
        statements.append(f"ALTER ROLE {role_name} IN DATABASE {database_name} RESET {key};")
        if key in previous:
            statements.append(
                f"ALTER ROLE {role_name} IN DATABASE {database_name} "
                f"SET {key} = {sql_literal(previous[key])};"
            )
    return "\n".join(statements)


def parse_worker_activity(
    payload: str,
    *,
    host: InventoryHost,
    sampled_at_unix: float,
) -> list[WorkerActivity]:
    rows: list[WorkerActivity] = []
    for raw_line in payload.splitlines():
        if not raw_line.strip():
            continue
        if "\x1f" in raw_line:
            values = raw_line.split("\x1f", 7)
        elif "\t" in raw_line:
            values = raw_line.split("\t", 7)
        elif "\\t" in raw_line:
            values = raw_line.split("\\t", 7)
        else:
            values = raw_line.split("|", 7)
        if len(values) == 8:
            (
                sampled_text,
                pid_text,
                application_name,
                query_id_text,
                user_name,
                state,
                query_started_text,
                query,
            ) = values
            observed_at = float(sampled_text)
            query_started_at = float(query_started_text) if query_started_text.strip() else None
        elif len(values) == 6:
            pid_text, application_name, query_id_text, user_name, state, query = values
            observed_at = sampled_at_unix
            query_started_at = None
        else:
            continue
        match = WORKER_APPLICATION_RE.fullmatch(application_name.strip())
        if not match:
            continue
        query_id = int(query_id_text) if query_id_text.strip() else None
        rows.append(
            WorkerActivity(
                host=host.name,
                region=host.logical_region,
                sampled_at_unix=observed_at,
                query_started_at_unix=query_started_at,
                pid=int(pid_text),
                global_pid=int(match.group("global_pid")),
                query_id=query_id,
                user_name=user_name,
                state=state,
                query=query,
            )
        )
    return rows


def activity_query_sql() -> str:
    return """
SELECT extract(epoch FROM clock_timestamp()),
       pid,
       application_name,
       query_id,
       usename,
       state,
       extract(epoch FROM query_start),
       regexp_replace(query, E'[\\n\\r\\t]+', ' ', 'g')
FROM pg_stat_activity
WHERE application_name LIKE 'citus_internal gpid=%'
  AND state = 'active'
ORDER BY pid;
""".strip()


def regional_activity_query_sql(trace_token: str) -> str:
    return f"""
SET auto_explain.log_min_duration = -1;
SELECT extract(epoch FROM clock_timestamp()),
       pid,
       global_pid,
       application_name,
       query_id,
       usename,
       state,
       extract(epoch FROM query_start),
       regexp_replace(query, E'[\\n\\r\\t]+', ' ', 'g')
FROM citus_stat_activity
WHERE application_name LIKE {sql_literal(trace_token + "%")}
  AND state = 'active'
ORDER BY pid;
""".strip()


def parse_regional_activity(
    payload: str,
    *,
    host: InventoryHost,
    sampled_at_unix: float,
) -> list[RegionalActivity]:
    rows: list[RegionalActivity] = []
    for raw_line in payload.splitlines():
        if not raw_line.strip():
            continue
        values = raw_line.split("\x1f", 8)
        if len(values) == 9:
            (
                sampled_text,
                pid_text,
                global_pid_text,
                app_name,
                query_id_text,
                user_name,
                state,
                query_started_text,
                query,
            ) = values
            observed_at = float(sampled_text)
            query_started_at = float(query_started_text) if query_started_text.strip() else None
        elif len(values) == 7:
            pid_text, global_pid_text, app_name, query_id_text, user_name, state, query = values
            observed_at = sampled_at_unix
            query_started_at = None
        else:
            continue
        rows.append(
            RegionalActivity(
                host=host.name,
                region=host.logical_region,
                sampled_at_unix=observed_at,
                query_started_at_unix=query_started_at,
                pid=int(pid_text),
                global_pid=int(global_pid_text),
                application_name=app_name,
                query_id=int(query_id_text) if query_id_text.strip() else None,
                user_name=user_name,
                state=state,
                query=query,
            )
        )
    return rows


def extract_explain_json(psql_stdout: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(psql_stdout):
        if character not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(psql_stdout[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value[0]
        if isinstance(value, dict):
            return value
    raise ValueError("psql output did not contain EXPLAIN JSON")


def citus_task_queries(value: Any) -> list[str]:
    """Return normalized SQL for every task serialized in a Citus coordinator plan."""
    result: list[str] = []

    def visit(candidate: Any) -> None:
        if isinstance(candidate, dict):
            tasks = candidate.get("Tasks")
            if isinstance(tasks, list):
                for task in tasks:
                    if not isinstance(task, dict):
                        continue
                    query = next(
                        (
                            str(task[key])
                            for key in TASK_QUERY_KEYS
                            if task.get(key) not in (None, "")
                        ),
                        "",
                    )
                    if query:
                        result.append(normalize_task_sql(query))
            for key, nested in candidate.items():
                if key == "Tasks":
                    continue
                if isinstance(nested, (dict, list)):
                    visit(nested)
        elif isinstance(candidate, list):
            for nested in candidate:
                visit(nested)

    visit(value)
    return sorted(result)


def infer_global_pid_from_worker_tasks(
    regional_plan: Any,
    worker_documents: Iterable[dict[str, Any]],
    *,
    excluded_global_pids: Iterable[int] = (),
) -> dict[str, Any]:
    """Infer one global PID only when worker SQL fully and uniquely covers regional tasks."""
    expected = Counter(citus_task_queries(regional_plan))
    excluded = set(excluded_global_pids)
    observed: dict[int, Counter[str]] = defaultdict(Counter)
    for document in worker_documents:
        global_pid = document.get("global_pid")
        plan = document.get("plan")
        if not isinstance(global_pid, int) or global_pid in excluded or not isinstance(plan, dict):
            continue
        query = str(plan.get("Query Text") or "")
        if query:
            observed[global_pid][normalize_task_sql(query)] += 1

    expected_count = sum(expected.values())
    candidates: list[dict[str, Any]] = []
    for global_pid, actual in sorted(observed.items()):
        matched = sum(min(count, actual.get(query, 0)) for query, count in expected.items())
        candidates.append(
            {
                "global_pid": global_pid,
                "matched_task_queries": matched,
                "expected_task_queries": expected_count,
            }
        )
    exact = [
        item
        for item in candidates
        if expected_count and item["matched_task_queries"] == expected_count
    ]
    return {
        "status": "unique" if len(exact) == 1 else ("not_found" if not exact else "ambiguous"),
        "global_pid": exact[0]["global_pid"] if len(exact) == 1 else None,
        "expected_task_queries": expected_count,
        "candidates": candidates,
    }


def normalize_task_sql(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().rstrip(";")


def extract_auto_explain_documents(log_text: str) -> list[dict[str, Any]]:
    """Extract JSON auto_explain payloads and the worker PID from stderr logs."""
    lines = log_text.splitlines()
    documents: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not PLAN_MARKER_RE.search(line):
            index += 1
            continue
        pid_match = LOG_PID_RE.search(line)
        application_match = LOG_APPLICATION_RE.search(line)
        marker_match = PLAN_MARKER_RE.search(line)
        epoch_match = LOG_EPOCH_RE.search(line)
        application_name = (
            application_match.group("application_name") if application_match else None
        )
        worker_match = WORKER_APPLICATION_RE.fullmatch(application_name or "")
        payload_lines: list[str] = []
        index += 1
        started = False
        while index < len(lines):
            candidate = lines[index]
            stripped = candidate.strip()
            if started and PLAN_MARKER_RE.search(candidate):
                break
            if not started and not stripped.startswith("{") and not stripped.startswith("["):
                index += 1
                continue
            started = True
            payload_lines.append(candidate)
            index += 1
            payload = _decode_auto_explain_payload(payload_lines)
            if payload is None:
                continue
            documents.append(
                {
                    "pid": int(pid_match.group("pid")) if pid_match else None,
                    "application_name": application_name,
                    "global_pid": int(worker_match.group("global_pid")) if worker_match else None,
                    "duration_ms": (
                        float(marker_match.group("duration_ms")) if marker_match else None
                    ),
                    "completed_at_unix": (
                        float(epoch_match.group("epoch")) if epoch_match else None
                    ),
                    "started_at_unix": (
                        float(epoch_match.group("epoch"))
                        - float(marker_match.group("duration_ms")) / 1000.0
                        if epoch_match and marker_match
                        else None
                    ),
                    "timing_source": (
                        "auto_explain_log_epoch_and_duration"
                        if epoch_match and marker_match
                        else "auto_explain_duration_only"
                        if marker_match
                        else "unavailable"
                    ),
                    "plan": payload,
                }
            )
            break
    return documents


def _decode_auto_explain_payload(lines: list[str]) -> dict[str, Any] | None:
    try:
        payload = json.loads("\n".join(_sanitize_citus_remote_plan_json_lines(lines)))
    except json.JSONDecodeError:
        return None
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        payload = payload[0]
    return payload if isinstance(payload, dict) else None


def _sanitize_citus_remote_plan_json_lines(lines: list[str]) -> list[str]:
    """Remove Citus text plans embedded unquoted inside otherwise valid JSON."""
    sanitized: list[str] = []
    skip_remote_plan = False
    for line in lines:
        stripped = line.strip()
        if skip_remote_plan:
            if stripped.startswith("]"):
                skip_remote_plan = False
            continue
        if '"Remote Plan": [' in stripped:
            indent = line[: len(line) - len(line.lstrip())]
            sanitized.append(f'{indent}"Remote Plan": []')
            skip_remote_plan = True
            continue
        sanitized.append(line)
    return sanitized


def link_documents_to_activity(
    documents: Iterable[dict[str, Any]],
    activity: Iterable[WorkerActivity],
) -> list[dict[str, Any]]:
    by_pid: dict[int, WorkerActivity] = {}
    for sample in activity:
        by_pid[sample.pid] = sample
    linked: list[dict[str, Any]] = []
    for document in documents:
        pid = document.get("pid")
        sample = by_pid.get(pid) if isinstance(pid, int) else None
        logged_global_pid = document.get("global_pid")
        global_pid = logged_global_pid if isinstance(logged_global_pid, int) else None
        if global_pid is None and sample is not None:
            global_pid = sample.global_pid
        linked.append(
            {
                **document,
                "global_pid": global_pid,
                "query_id": sample.query_id if sample else None,
                "worker_query": sample.query if sample else None,
                "identity_status": (
                    "linked_from_log_prefix"
                    if isinstance(logged_global_pid, int)
                    else "linked_from_activity"
                    if sample
                    else "unresolved_pid"
                ),
            }
        )
    return linked


def new_trace_token(prefix: str = "mrtrace") -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def sample_until_complete(
    process: subprocess.Popen[str],
    *,
    workers: Iterable[InventoryHost],
    sample: Callable[[InventoryHost], str],
    interval_seconds: float,
) -> list[WorkerActivity]:
    observations: list[WorkerActivity] = []
    worker_list = list(workers)
    while process.poll() is None:
        sampled_at = time.time()
        for worker in worker_list:
            observations.extend(
                parse_worker_activity(
                    sample(worker),
                    host=worker,
                    sampled_at_unix=sampled_at,
                )
            )
        time.sleep(interval_seconds)
    return observations


def ssh_command(*, host: str, user: str, key_file: Path | None, remote: str) -> list[str]:
    command = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=15",
    ]
    if key_file is not None:
        command.extend(["-i", str(key_file), "-o", "IdentitiesOnly=yes"])
    command.extend([f"{user}@{host}", f"bash -lc {shlex.quote(remote)}"])
    return command
