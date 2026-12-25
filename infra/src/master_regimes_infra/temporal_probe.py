from __future__ import annotations

import json
import shlex
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from master_regimes_infra.worker_plan_probe import (
    InventoryHost,
    RegionalActivity,
    WorkerActivity,
    sql_literal,
    ssh_command,
)


@dataclass
class ActivitySampler:
    host: InventoryHost
    kind: str
    process: subprocess.Popen[str]
    output_path: Path
    error_path: Path
    output_handle: TextIO
    error_handle: TextIO
    ssh_user: str
    key_file: Path | None
    database: str
    application_name: str


def regional_snapshot_sql(trace_tokens: list[str]) -> str:
    predicates = " OR ".join(
        f"application_name LIKE {sql_literal(token + '%')}" for token in trace_tokens
    )
    return f"""
SELECT jsonb_build_object(
  'sampled_at_unix', extract(epoch FROM clock_timestamp()),
  'activities', COALESCE(jsonb_agg(jsonb_build_object(
    'pid', pid,
    'global_pid', 0,
    'application_name', application_name,
    'query_id', query_id,
    'user_name', usename,
    'state', state,
    'query_started_at_unix', extract(epoch FROM query_start),
    'query', regexp_replace(query, E'[\\n\\r\\t]+', ' ', 'g')
  ) ORDER BY pid), '[]'::jsonb)
)::text
FROM pg_stat_activity
WHERE ({predicates}) AND state = 'active';
""".strip()


def worker_snapshot_sql() -> str:
    return """
SELECT jsonb_build_object(
  'sampled_at_unix', extract(epoch FROM clock_timestamp()),
  'activities', COALESCE(jsonb_agg(jsonb_build_object(
    'pid', pid,
    'application_name', application_name,
    'query_id', query_id,
    'user_name', usename,
    'state', state,
    'query_started_at_unix', extract(epoch FROM query_start),
    'query', regexp_replace(query, E'[\\n\\r\\t]+', ' ', 'g')
  ) ORDER BY pid), '[]'::jsonb)
)::text
FROM pg_stat_activity
WHERE application_name LIKE 'citus_internal gpid=%' AND state = 'active';
""".strip()


def start_activity_samplers(
    *,
    coordinators: list[InventoryHost],
    workers: list[InventoryHost],
    trace_tokens: list[str],
    ssh_user: str,
    key_file: Path | None,
    database: str,
    interval_seconds: float,
    output_dir: Path,
) -> list[ActivitySampler]:
    output_dir.mkdir(parents=True, exist_ok=True)
    samplers: list[ActivitySampler] = []
    definitions = [
        *(("regional", host, regional_snapshot_sql(trace_tokens)) for host in coordinators),
        *(("worker", host, worker_snapshot_sql()) for host in workers),
    ]
    try:
        for kind, host, sql in definitions:
            application_name = f"citracer_ts_{uuid.uuid4().hex[:12]}"
            output_path = output_dir / f"{host.name}-{kind}.jsonl"
            error_path = output_dir / f"{host.name}-{kind}.stderr"
            output_handle = output_path.open("w", encoding="utf-8")
            error_handle = error_path.open("w", encoding="utf-8")
            watch_script = f"{sql}\n\\watch {interval_seconds:.6f}\n"
            remote = (
                f"printf %s {shlex.quote(watch_script)} | "
                "sudo -u postgres env "
                f"PGAPPNAME={application_name} "
                "PGOPTIONS='-c auto_explain.log_min_duration=-1' "
                "psql -X -qAt -v ON_ERROR_STOP=1 "
                f"-d {shlex.quote(database)}"
            )
            process = subprocess.Popen(
                ssh_command(
                    host=host.address,
                    user=ssh_user,
                    key_file=key_file,
                    remote=remote,
                ),
                text=True,
                stdout=output_handle,
                stderr=error_handle,
            )
            samplers.append(
                ActivitySampler(
                    host=host,
                    kind=kind,
                    process=process,
                    output_path=output_path,
                    error_path=error_path,
                    output_handle=output_handle,
                    error_handle=error_handle,
                    ssh_user=ssh_user,
                    key_file=key_file,
                    database=database,
                    application_name=application_name,
                )
            )
    except Exception:
        stop_activity_samplers(samplers)
        raise
    return samplers


def wait_for_sampler_readiness(
    samplers: list[ActivitySampler], *, timeout_seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        for sampler in samplers:
            sampler.output_handle.flush()
        if all(sampler.output_path.stat().st_size > 0 for sampler in samplers):
            return
        failed = [sampler.host.name for sampler in samplers if sampler.process.poll() is not None]
        if failed:
            raise RuntimeError(f"Activity sampler exited before readiness: {failed}")
        time.sleep(0.02)
    missing = [sampler.host.name for sampler in samplers if sampler.output_path.stat().st_size == 0]
    raise TimeoutError(f"Activity samplers did not become ready: {missing}")


def stop_activity_samplers(samplers: list[ActivitySampler]) -> None:
    for sampler in samplers:
        if sampler.process.poll() is None:
            sampler.process.terminate()
    for sampler in samplers:
        if sampler.process.poll() is None:
            try:
                sampler.process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                sampler.process.kill()
                sampler.process.wait(timeout=3.0)
        sampler.output_handle.close()
        sampler.error_handle.close()
    with ThreadPoolExecutor(max_workers=max(len(samplers), 1)) as executor:
        list(executor.map(_terminate_remote_sampler, samplers))


def _terminate_remote_sampler(sampler: ActivitySampler) -> None:
    sql = (
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        f"WHERE application_name = {sql_literal(sampler.application_name)} "
        "AND pid <> pg_backend_pid();"
    )
    remote = (
        "sudo -u postgres psql -X -qAt -v ON_ERROR_STOP=1 "
        f"-d {shlex.quote(sampler.database)}"
    )
    try:
        subprocess.run(
            ssh_command(
                host=sampler.host.address,
                user=sampler.ssh_user,
                key_file=sampler.key_file,
                remote=remote,
            ),
            input=sql,
            text=True,
            capture_output=True,
            check=False,
            timeout=10.0,
        )
    except (OSError, subprocess.SubprocessError):
        return


def read_activity_snapshots(samplers: list[ActivitySampler]) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    for sampler in samplers:
        for raw_line in sampler.output_path.read_text(encoding="utf-8").splitlines():
            try:
                payload = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get("activities"), list):
                continue
            snapshots.append(
                {
                    "host": sampler.host.name,
                    "region": sampler.host.logical_region,
                    "kind": sampler.kind,
                    "sampled_at_unix": float(payload["sampled_at_unix"]),
                    "activities": payload["activities"],
                }
            )
    return sorted(
        snapshots,
        key=lambda item: (float(item["sampled_at_unix"]), item["host"], item["kind"]),
    )


def activity_rows(
    snapshots: list[dict[str, Any]],
) -> tuple[list[RegionalActivity], list[WorkerActivity]]:
    regional: list[RegionalActivity] = []
    workers: list[WorkerActivity] = []
    for snapshot in snapshots:
        sampled_at = float(snapshot["sampled_at_unix"])
        for item in snapshot["activities"]:
            if snapshot["kind"] == "regional":
                regional.append(
                    RegionalActivity(
                        host=str(snapshot["host"]),
                        region=str(snapshot["region"]),
                        sampled_at_unix=sampled_at,
                        query_started_at_unix=optional_float(item.get("query_started_at_unix")),
                        pid=int(item["pid"]),
                        global_pid=int(item["global_pid"]),
                        application_name=str(item["application_name"]),
                        query_id=optional_int(item.get("query_id")),
                        user_name=str(item.get("user_name") or ""),
                        state=str(item.get("state") or ""),
                        query=str(item.get("query") or ""),
                    )
                )
                continue
            global_pid = global_pid_from_application(str(item.get("application_name") or ""))
            if global_pid is None:
                continue
            workers.append(
                WorkerActivity(
                    host=str(snapshot["host"]),
                    region=str(snapshot["region"]),
                    sampled_at_unix=sampled_at,
                    query_started_at_unix=optional_float(item.get("query_started_at_unix")),
                    pid=int(item["pid"]),
                    global_pid=global_pid,
                    query_id=optional_int(item.get("query_id")),
                    user_name=str(item.get("user_name") or ""),
                    state=str(item.get("state") or ""),
                    query=str(item.get("query") or ""),
                )
            )
    return regional, workers


def completion_upper_bounds(
    intervals: list[dict[str, Any]], snapshots: list[dict[str, Any]], *, kind: str
) -> None:
    relevant = [item for item in snapshots if item["kind"] == kind]
    for interval in intervals:
        last_seen = float(interval["last_seen_at_unix"])
        for snapshot in relevant:
            if snapshot["host"] != interval["host"]:
                continue
            sampled_at = float(snapshot["sampled_at_unix"])
            if sampled_at <= last_seen:
                continue
            if not any(
                activity_matches_interval(activity, interval, kind)
                for activity in snapshot["activities"]
            ):
                interval["next_absent_at_unix"] = sampled_at
                interval["completion_window_ms"] = (sampled_at - last_seen) * 1000.0
                break


def activity_matches_interval(
    activity: dict[str, Any], interval: dict[str, Any], kind: str
) -> bool:
    if int(activity.get("pid") or 0) != int(interval["pid"]):
        return False
    if kind == "regional":
        return (
            int(activity.get("global_pid") or 0) == int(interval["global_pid"])
            and str(activity.get("application_name") or "") == interval["application_name"]
        )
    return global_pid_from_application(str(activity.get("application_name") or "")) == int(
        interval["global_pid"]
    )


def global_pid_from_application(value: str) -> int | None:
    marker = "gpid="
    if marker not in value:
        return None
    suffix = value.split(marker, 1)[1].split()[0]
    return int(suffix) if suffix.isdigit() else None


def optional_int(value: Any) -> int | None:
    return None if value is None or value == "" else int(value)


def optional_float(value: Any) -> float | None:
    return None if value is None or value == "" else float(value)
