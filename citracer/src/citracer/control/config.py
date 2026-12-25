from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citracer.agent.config import resolve_path

TARGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
MAX_QUERY_SECONDS = 300.0


@dataclass(frozen=True)
class QueryTarget:
    target_id: str
    node_id: str
    database: str
    label: str = ""
    node_role: str = "gac"
    logical_region: str | None = None
    description: str = ""
    default: bool = False
    distributed_trace_supported: bool = True
    postgres_command: tuple[str, ...] = ("psql",)
    postgres_service: str | None = None
    read_only: bool = True
    max_query_seconds: float = MAX_QUERY_SECONDS

    def connection_arguments(self) -> list[str]:
        if self.postgres_service:
            return ["-d", f"service={self.postgres_service} dbname={self.database}"]
        return ["-d", self.database]


@dataclass(frozen=True)
class ControllerConfig:
    server_id: str
    data_dir: Path
    nodes_file: Path | None
    targets: tuple[QueryTarget, ...]
    trace_catalog_file: Path | None = None
    live_capture: bool = True
    bind_host: str = "127.0.0.1"
    port: int = 8750
    public_base_url: str = ""
    auth_required: bool = True
    max_request_bytes: int = 1_048_576
    max_sql_bytes: int = 512 * 1024
    max_result_bytes: int = 64 * 1024 * 1024
    max_concurrent_runs: int = 1
    max_queued_runs: int = 16
    default_ttl_seconds: float = 1800.0
    regional_database: str = "app"
    require_hook_capture: bool = True
    activity_sampling: bool = True
    auto_explain_crosscheck: bool = False
    probe_targets_on_startup: bool = True
    target_probe_timeout_seconds: float = 3.0
    cors_allowed_origins: tuple[str, ...] = ()
    # Optional automatic storage retention and quota thresholds. All default to
    # None for backwards compatibility; see control.retention.DEFAULT_PRODUCTION_POLICY
    # for recommended production settings.
    max_stored_runs: int | None = None
    max_store_bytes: int | None = None
    run_retention_seconds: float | None = None
    min_free_bytes: int | None = None

    def target(self, target_id: str) -> QueryTarget:
        for target in self.targets:
            if target.target_id == target_id:
                return target
        raise ValueError(f"unknown query target: {target_id!r}")


def load_controller_config(path: Path) -> ControllerConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("controller config must be a JSON object")
    catalog_override = os.environ.get("CITRACER_TRACE_CATALOG_FILE")
    if catalog_override:
        raw["trace_catalog_file"] = str(Path(catalog_override).expanduser().resolve())
    return parse_controller_config(raw, base_dir=path.parent)


def parse_controller_config(
    raw: dict[str, Any], *, base_dir: Path = Path(".")
) -> ControllerConfig:
    # A catalog-only controller serves saved traces and comparisons. It has no
    # node agents or query targets, so it never probes the capture topology.
    live_capture = bool(raw.get("live_capture", True))
    required = ("server_id", "data_dir", "nodes_file", "targets") if live_capture else (
        "server_id",
        "data_dir",
    )
    missing = [name for name in required if raw.get(name) is None or raw.get(name) == ""]
    if missing:
        raise ValueError(f"controller config is missing required fields: {', '.join(missing)}")

    targets_raw = raw.get("targets", [])
    if not isinstance(targets_raw, list) or (live_capture and not targets_raw):
        raise ValueError("controller config requires a non-empty targets list")
    targets: list[QueryTarget] = []
    for item in targets_raw:
        if not isinstance(item, dict):
            raise ValueError("each query target must be an object")
        target_id = str(item.get("target_id") or "")
        if not TARGET_ID_RE.fullmatch(target_id):
            raise ValueError(f"invalid target_id: {target_id!r}")
        command = tuple(str(part) for part in item.get("postgres_command", ["psql"]))
        if not command or any(not part for part in command):
            raise ValueError(f"invalid postgres_command for target {target_id}")
        max_query_seconds = float(item.get("max_query_seconds", MAX_QUERY_SECONDS))
        if not 1.0 <= max_query_seconds <= MAX_QUERY_SECONDS:
            raise ValueError(
                f"max_query_seconds for target {target_id!r} must be between 1 and "
                f"{MAX_QUERY_SECONDS:g}"
            )
        targets.append(
            QueryTarget(
                target_id=target_id,
                node_id=str(item.get("node_id") or ""),
                database=str(item.get("database") or ""),
                label=str(item.get("label") or target_id),
                node_role=str(item.get("node_role") or "gac"),
                logical_region=(
                    str(item["logical_region"])
                    if item.get("logical_region")
                    else None
                ),
                description=str(item.get("description") or ""),
                default=bool(item.get("default", False)),
                distributed_trace_supported=bool(
                    item.get("distributed_trace_supported", True)
                ),
                postgres_command=command,
                postgres_service=(
                    str(item["postgres_service"])
                    if item.get("postgres_service")
                    else None
                ),
                read_only=bool(item.get("read_only", True)),
                max_query_seconds=max_query_seconds,
            )
        )
    if len({item.target_id for item in targets}) != len(targets):
        raise ValueError("controller config contains duplicate target IDs")
    if sum(item.default for item in targets) > 1:
        raise ValueError("controller config may define only one default query target")
    if any(not item.node_id or not item.database for item in targets):
        raise ValueError("every query target requires node_id and database")

    port = int(raw.get("port", 8750))
    if not 1 <= port <= 65535:
        raise ValueError("controller port must be between 1 and 65535")
    concurrency = int(raw.get("max_concurrent_runs", 1))
    if concurrency != 1:
        raise ValueError(
            "max_concurrent_runs must be 1 while one capture window covers the configured cluster"
        )
    max_queued_runs = int(raw.get("max_queued_runs", 16))
    if not 1 <= max_queued_runs <= 1000:
        raise ValueError("max_queued_runs must be between 1 and 1000")
    target_probe_timeout_seconds = float(raw.get("target_probe_timeout_seconds", 3.0))
    if not 0.5 <= target_probe_timeout_seconds <= 30.0:
        raise ValueError("target_probe_timeout_seconds must be between 0.5 and 30")
    max_stored_runs = _parse_optional_int(raw, "max_stored_runs", minimum=1)
    max_store_bytes = _parse_optional_int(raw, "max_store_bytes", minimum=1)
    run_retention_seconds = _parse_optional_positive_float(raw, "run_retention_seconds")
    min_free_bytes = _parse_optional_int(raw, "min_free_bytes", minimum=0)
    return ControllerConfig(
        server_id=str(raw["server_id"]),
        data_dir=resolve_path(str(raw["data_dir"]), base_dir),
        nodes_file=resolve_path(str(raw["nodes_file"]), base_dir) if raw.get("nodes_file") else None,
        targets=tuple(targets),
        live_capture=live_capture,
        trace_catalog_file=(
            resolve_path(str(raw["trace_catalog_file"]), base_dir)
            if raw.get("trace_catalog_file")
            else None
        ),
        bind_host=str(raw.get("bind_host", "127.0.0.1")),
        port=port,
        public_base_url=str(raw.get("public_base_url") or ""),
        auth_required=bool(raw.get("auth_required", True)),
        max_request_bytes=int(raw.get("max_request_bytes", 1_048_576)),
        max_sql_bytes=int(raw.get("max_sql_bytes", 512 * 1024)),
        max_result_bytes=int(raw.get("max_result_bytes", 64 * 1024 * 1024)),
        max_concurrent_runs=concurrency,
        max_queued_runs=max_queued_runs,
        default_ttl_seconds=float(raw.get("default_ttl_seconds", 1800.0)),
        regional_database=str(raw.get("regional_database") or "app"),
        require_hook_capture=bool(raw.get("require_hook_capture", True)),
        activity_sampling=bool(raw.get("activity_sampling", True)),
        auto_explain_crosscheck=bool(raw.get("auto_explain_crosscheck", False)),
        probe_targets_on_startup=bool(raw.get("probe_targets_on_startup", True)),
        target_probe_timeout_seconds=target_probe_timeout_seconds,
        cors_allowed_origins=tuple(str(item) for item in raw.get("cors_allowed_origins", [])),
        max_stored_runs=max_stored_runs,
        max_store_bytes=max_store_bytes,
        run_retention_seconds=run_retention_seconds,
        min_free_bytes=min_free_bytes,
    )


def _parse_optional_int(raw: dict[str, Any], name: str, *, minimum: int) -> int | None:
    value = raw.get(name)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer >= {minimum}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = int(value.strip())
        except ValueError as exc:
            raise ValueError(f"{name} must be an integer >= {minimum}") from exc
    else:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    if parsed < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return parsed


def _parse_optional_positive_float(raw: dict[str, Any], name: str) -> float | None:
    value = raw.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{name} must be a finite number > 0")
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{name} must be a finite number > 0")
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a finite number > 0") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ValueError(f"{name} must be > 0")
    return parsed
