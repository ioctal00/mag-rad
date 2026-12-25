from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DATABASE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]{0,62}$")
KNOWN_COLLECTORS = frozenset(
    {
        "clock",
        "postgres_activity",
        "postgres_auto_explain",
        "postgres_hook_events",
        "postgres_log",
        "postgres_metadata",
    }
)


@dataclass(frozen=True)
class NodeAgentConfig:
    node_id: str
    logical_region: str
    node_role: str
    spool_dir: Path
    database_endpoint: str = ""
    bind_host: str = "127.0.0.1"
    port: int = 8743
    auth_required: bool = True
    allowed_databases: tuple[str, ...] = ("postgres",)
    enabled_collectors: frozenset[str] = KNOWN_COLLECTORS
    postgres_command: tuple[str, ...] = ("psql",)
    postgres_log_sources: tuple[tuple[str, Path], ...] = ()
    postgres_hook_spool_dir: Path | None = None
    max_capture_seconds: float = 3600.0
    allow_broad_capture_windows: bool = False
    max_broad_capture_seconds: float = 120.0
    max_request_bytes: int = 1_048_576
    max_archive_bytes: int = 64 * 1024 * 1024
    max_spool_bytes: int = 1024 * 1024 * 1024
    terminal_capture_retention_seconds: float | None = 3600.0

    def log_source(self, name: str) -> Path:
        for source_name, path in self.postgres_log_sources:
            if source_name == name:
                return path
        raise ValueError(f"postgres log source is not allowed: {name!r}")

    def validate_database(self, database: str) -> str:
        if database not in self.allowed_databases:
            raise ValueError(f"database is not allowed: {database!r}")
        return database


def load_agent_config(path: Path) -> NodeAgentConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("agent config must be a JSON object")
    return parse_agent_config(raw, base_dir=path.parent)


def parse_agent_config(raw: dict[str, Any], *, base_dir: Path = Path(".")) -> NodeAgentConfig:
    required = ("node_id", "logical_region", "node_role", "spool_dir")
    missing = [key for key in required if not str(raw.get(key) or "").strip()]
    if missing:
        raise ValueError(f"agent config is missing required fields: {', '.join(missing)}")

    databases = tuple(str(item) for item in raw.get("allowed_databases", ["postgres"]))
    if not databases or any(not DATABASE_RE.fullmatch(item) for item in databases):
        raise ValueError("allowed_databases contains an invalid database name")

    collectors = frozenset(str(item) for item in raw.get("enabled_collectors", KNOWN_COLLECTORS))
    unknown_collectors = collectors - KNOWN_COLLECTORS
    if unknown_collectors:
        raise ValueError(f"unknown enabled collectors: {sorted(unknown_collectors)}")

    command = tuple(str(item) for item in raw.get("postgres_command", ["psql"]))
    if not command or any(not item for item in command):
        raise ValueError("postgres_command must contain at least one non-empty argument")

    log_sources_raw = raw.get("postgres_log_sources", {})
    if not isinstance(log_sources_raw, dict):
        raise ValueError("postgres_log_sources must be an object")
    log_sources: list[tuple[str, Path]] = []
    for name, value in sorted(log_sources_raw.items()):
        source_name = str(name).strip()
        if not source_name or not isinstance(value, str) or not value.strip():
            raise ValueError("postgres_log_sources contains an invalid source")
        log_sources.append((source_name, resolve_path(value, base_dir)))

    hook_spool_raw = raw.get("postgres_hook_spool_dir")
    hook_spool = (
        resolve_path(hook_spool_raw, base_dir)
        if isinstance(hook_spool_raw, str) and hook_spool_raw.strip()
        else None
    )

    port = int(raw.get("port", 8743))
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    max_capture_seconds = float(raw.get("max_capture_seconds", 3600.0))
    if not 1.0 <= max_capture_seconds <= 86_400.0:
        raise ValueError("max_capture_seconds must be between 1 and 86400")
    max_broad_capture_seconds = float(raw.get("max_broad_capture_seconds", 120.0))
    if not 1.0 <= max_broad_capture_seconds <= max_capture_seconds:
        raise ValueError(
            "max_broad_capture_seconds must be between 1 and max_capture_seconds"
        )
    max_archive_bytes = int(raw.get("max_archive_bytes", 64 * 1024 * 1024))
    max_spool_bytes = int(raw.get("max_spool_bytes", 1024 * 1024 * 1024))
    if max_archive_bytes < 1:
        raise ValueError("max_archive_bytes must be positive")
    if max_spool_bytes < max_archive_bytes:
        raise ValueError("max_spool_bytes must be at least max_archive_bytes")

    raw_retention = raw.get("terminal_capture_retention_seconds", 3600.0)
    if raw_retention is None:
        terminal_capture_retention_seconds: float | None = None
    else:
        if isinstance(raw_retention, bool) or not isinstance(raw_retention, (int, float, str)):
            raise ValueError("terminal_capture_retention_seconds must be positive")
        terminal_capture_retention_seconds = float(raw_retention)
        if (
            not math.isfinite(terminal_capture_retention_seconds)
            or terminal_capture_retention_seconds <= 0.0
        ):
            raise ValueError("terminal_capture_retention_seconds must be positive")

    return NodeAgentConfig(
        node_id=str(raw["node_id"]),
        logical_region=str(raw["logical_region"]),
        node_role=str(raw["node_role"]),
        spool_dir=resolve_path(str(raw["spool_dir"]), base_dir),
        database_endpoint=str(raw.get("database_endpoint") or ""),
        bind_host=str(raw.get("bind_host", "127.0.0.1")),
        port=port,
        auth_required=bool(raw.get("auth_required", True)),
        allowed_databases=databases,
        enabled_collectors=collectors,
        postgres_command=command,
        postgres_log_sources=tuple(log_sources),
        postgres_hook_spool_dir=hook_spool,
        max_capture_seconds=max_capture_seconds,
        allow_broad_capture_windows=bool(raw.get("allow_broad_capture_windows", False)),
        max_broad_capture_seconds=max_broad_capture_seconds,
        max_request_bytes=int(raw.get("max_request_bytes", 1_048_576)),
        max_archive_bytes=max_archive_bytes,
        max_spool_bytes=max_spool_bytes,
        terminal_capture_retention_seconds=terminal_capture_retention_seconds,
    )


def resolve_path(value: str, base_dir: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base_dir / path).resolve()
