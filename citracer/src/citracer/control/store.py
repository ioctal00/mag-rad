from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from citracer.control.retention import (
    StorageRetentionPolicy,
    enforce_retention,
    storage_usage_summary,
)

RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}\.[0-9]{6}Z--[a-z0-9][a-z0-9-]{0,47}(?:--[0-9]{2})?$")


class RunStore:
    def __init__(
        self,
        data_dir: Path,
        *,
        retention_policy: StorageRetentionPolicy | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.runs_dir = data_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.retention_policy = retention_policy or StorageRetentionPolicy()
        self._recover_interrupted_runs()
        if self.retention_policy.is_enabled:
            self.enforce_retention()

    def enforce_retention(
        self,
        *,
        protect_run_ids: set[str] | None = None,
        now_unix: float | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            return enforce_retention(
                self.runs_dir,
                self.retention_policy,
                protect_run_ids=protect_run_ids,
                now_unix=now_unix,
            )

    def storage_summary(self) -> dict[str, Any]:
        with self.lock:
            return storage_usage_summary(self.runs_dir)

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            created_at = time.time()
            run_id = self._new_run_id(str(request.get("label") or "query"))
            run_dir = self.runs_dir / run_id
            for relative in ("capture", "execution", "source", "trace", "views"):
                (run_dir / relative).mkdir(parents=True, exist_ok=False)
            write_json_atomic(run_dir / "request.json", request)
            (run_dir / "query.sql").write_text(str(request["sql"]), encoding="utf-8")
            state = {
                "schema_version": "citracer-run-state-v1",
                "run_id": run_id,
                "trace_id": run_id,
                "label": str(request.get("label") or "query"),
                "target_id": str(request["target_id"]),
                "status": "queued",
                "phase": "queued",
                "progress": 0.0,
                "revision": 1,
                "created_at_unix": created_at,
                "started_at_unix": None,
                "execution_started_at_unix": None,
                "finished_at_unix": None,
                "timeout_seconds": float(request.get("timeout_seconds") or 300.0),
                "error": None,
                "warnings": [],
                "links": run_links(run_id),
            }
            write_json_atomic(run_dir / "run.json", state)
            append_json_line(run_dir / "events.jsonl", state_event(state, "run_created"))
            return state

    def update(self, run_id: str, **changes: Any) -> dict[str, Any]:
        with self.lock:
            state = self.get(run_id)
            state.update(changes)
            state["revision"] = int(state.get("revision") or 0) + 1
            write_json_atomic(self.path(run_id) / "run.json", state)
            append_json_line(
                self.path(run_id) / "events.jsonl",
                state_event(state, str(changes.get("phase") or changes.get("status") or "updated")),
            )
            return state

    def get(self, run_id: str) -> dict[str, Any]:
        path = self.path(run_id) / "run.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"invalid run state: {run_id}")
        return value

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        paths = sorted(self.runs_dir.glob("*/run.json"), reverse=True)[:limit]
        return [json.loads(path.read_text(encoding="utf-8")) for path in paths]

    def delete(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            state = self.get(run_id)
            if state.get("status") in {"queued", "running"}:
                raise ValueError(f"cannot delete active run: {run_id}")
            run_dir = self.path(run_id)
            size_bytes = sum(
                path.stat().st_size for path in run_dir.rglob("*") if path.is_file()
            )
            shutil.rmtree(run_dir)
            return {
                "status": "deleted",
                "run_id": run_id,
                "removed_size_bytes": size_bytes,
            }

    def path(self, run_id: str) -> Path:
        if not RUN_ID_RE.fullmatch(run_id):
            raise ValueError(f"invalid run ID: {run_id!r}")
        path = self.runs_dir / run_id
        if not path.is_dir():
            raise KeyError(f"unknown run: {run_id}")
        return path

    def artifact_path(self, run_id: str, relative: str) -> Path:
        root = self.path(run_id).resolve()
        candidate = (root / relative).resolve()
        if root != candidate and root not in candidate.parents:
            raise ValueError("artifact path leaves the run directory")
        if candidate.is_file():
            return candidate
        if candidate.suffix.lower() == ".json":
            gz_candidate = (root / f"{relative}.gz").resolve()
            if root != gz_candidate and root not in gz_candidate.parents:
                raise ValueError("artifact path leaves the run directory")
            if gz_candidate.is_file():
                return gz_candidate
        raise KeyError(f"unknown run artifact: {relative}")

    def artifact_index(self, run_id: str) -> list[dict[str, Any]]:
        root = self.path(run_id)
        result: list[dict[str, Any]] = []
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            if path.name.startswith(".") and ".tmp-" in path.name:
                continue
            relative = path.relative_to(root).as_posix()
            result.append(
                {
                    "path": relative,
                    "size_bytes": path.stat().st_size,
                    "media_type": media_type(path),
                    "download_url": f"/v1/runs/{run_id}/artifacts/{relative}",
                }
            )
        return result

    def _new_run_id(self, label: str) -> str:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        slug = slugify(label)
        base = f"{timestamp}--{slug}"
        candidate = base
        sequence = 2
        while (self.runs_dir / candidate).exists():
            candidate = f"{base}--{sequence:02d}"
            sequence += 1
        return candidate

    def _recover_interrupted_runs(self) -> None:
        for path in self.runs_dir.glob("*/run.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if state.get("status") in {"queued", "running"}:
                state.update(
                    {
                        "status": "aborted",
                        "phase": "controller_restart",
                        "finished_at_unix": time.time(),
                        "error": "central controller restarted before the run completed",
                        "revision": int(state.get("revision") or 0) + 1,
                    }
                )
                write_json_atomic(path, state)


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (slug or "query")[:48].rstrip("-")


def run_links(run_id: str) -> dict[str, str]:
    root = f"/v1/runs/{run_id}"
    return {
        "self": root,
        "wait": root + "/wait",
        "artifacts": root + "/artifacts",
        "summary": root + "/views/summary",
        "execution_account": root + "/views/execution-account",
        "operator_graph": root + "/views/operator-graph",
        "placement_graph": root + "/views/placement-graph",
        "timeline": root + "/views/timeline",
        "metrics": root + "/views/metrics",
        "compare": "/v1/comparisons",
    }


def state_event(state: dict[str, Any], event: str) -> dict[str, Any]:
    return {
        "at_unix": time.time(),
        "event": event,
        "revision": state.get("revision"),
        "status": state.get("status"),
        "phase": state.get("phase"),
        "progress": state.get("progress"),
    }


def write_json_atomic(
    path: Path,
    value: Any,
    *,
    cache_children: bool = False,
) -> None:
    from citracer.core.model import _active_canonical_cache, iter_canonical_json_bytes

    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    if _active_canonical_cache() is not None:
        with temporary.open("wb") as handle:
            for chunk in iter_canonical_json_bytes(value, cache_children=cache_children):
                handle.write(chunk)
            handle.write(b"\n")
    else:
        temporary.write_text(json.dumps(value, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def write_json_gz_atomic(
    path: Path,
    value: Any,
    *,
    compresslevel: int = 3,
    cache_children: bool = False,
) -> None:
    from citracer.core.model import _active_canonical_cache, iter_canonical_json_bytes

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with temporary.open("wb") as raw_handle:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw_handle,
                compresslevel=compresslevel,
                mtime=0,
            ) as gz_handle:
                if _active_canonical_cache() is not None:
                    for chunk in iter_canonical_json_bytes(
                        value, cache_children=cache_children
                    ):
                        gz_handle.write(chunk)
                    gz_handle.write(b"\n")
                else:
                    gz_handle.write(
                        (json.dumps(value, separators=(",", ":")) + "\n").encode("utf-8")
                    )
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _resolve_json_maybe_gz_path(path: Path) -> Path:
    if path.is_file():
        return path
    if path.suffix.lower() == ".gz":
        plain = path.with_suffix("")
        if plain.is_file():
            return plain
    else:
        compressed = path.with_name(f"{path.name}.gz")
        if compressed.is_file():
            return compressed
    raise FileNotFoundError(path)


def read_json_maybe_gz(path: Path) -> Any:
    resolved = _resolve_json_maybe_gz_path(path)
    with resolved.open("rb") as raw_handle:
        magic = raw_handle.read(2)
        raw_handle.seek(0)
        if resolved.suffix.lower() == ".gz" or magic == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=raw_handle, mode="rb") as gz_handle:
                return json.load(gz_handle)
        return json.load(raw_handle)


def write_json_text_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    temporary.write_text(text + "\n", encoding="utf-8")
    os.replace(temporary, path)


def append_json_line(path: Path, value: Any) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, sort_keys=True) + "\n")


def media_type(path: Path) -> str:
    return {
        ".json": "application/json",
        ".jsonl": "application/x-ndjson",
        ".sql": "application/sql",
        ".csv": "text/csv",
        ".log": "text/plain",
        ".txt": "text/plain",
        ".gz": "application/gzip",
        ".svg": "image/svg+xml",
        ".png": "image/png",
    }.get(path.suffix.lower(), "application/octet-stream")
