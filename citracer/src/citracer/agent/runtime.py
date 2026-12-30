from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from citracer.agent.collectors import (
    Artifact,
    CollectorStopError,
    CollectorContext,
    RunningCollector,
    artifact_for,
    collector_registry,
    hook_event_document,
    legacy_hook_event_paths,
    postgres_control_json,
    read_hook_event_file,
    read_hook_queue_status,
    wait_for_hook_queue,
    write_json,
)
from citracer.agent.config import NodeAgentConfig
from citracer.agent.hardware import collect_hardware_inventory
from citracer.agent.protocol import (
    IDENTIFIER_RE,
    PROTOCOL_VERSION,
    CaptureRequest,
    CollectorRequest,
)


@dataclass
class CaptureSession:
    request: CaptureRequest
    capture_dir: Path
    started_at_unix: float
    deadline_monotonic: float
    collectors: list[RunningCollector] = field(default_factory=list)
    status: str = "active"
    finished_at_unix: float | None = None
    artifacts: list[Artifact] = field(default_factory=list)
    error: str | None = None


class CaptureRuntime:
    def __init__(self, config: NodeAgentConfig) -> None:
        self.config = config
        self.config.spool_dir.mkdir(parents=True, exist_ok=True)
        self.registry = collector_registry()
        self.sessions: dict[str, CaptureSession] = {}
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self._recover_sessions()
        self.reaper = threading.Thread(target=self._reap_expired, daemon=True)
        self.reaper.start()

    def start(self, request: CaptureRequest) -> dict[str, Any]:
        with self.lock:
            self.prune_spool()
            if request.capture_id in self.sessions:
                raise ValueError(f"capture already exists: {request.capture_id}")
            self._require_spool_capacity(self.config.max_archive_bytes)
            if any(item.name == "postgres_hook_events" for item in request.collectors):
                hook_active = any(
                    session.status == "active"
                    and any(
                        item.name == "postgres_hook_events"
                        for item in session.request.collectors
                    )
                    for session in self.sessions.values()
                )
                if hook_active:
                    raise ValueError("a PostgreSQL hook capture is already active")
            capture_dir = self.config.spool_dir / request.capture_id
            if capture_dir.exists():
                raise ValueError(f"capture directory already exists: {request.capture_id}")
            capture_dir.mkdir(mode=0o750)
            context = CollectorContext(
                config=self.config,
                capture_id=request.capture_id,
                trace_tokens=request.trace_tokens,
                capture_dir=capture_dir,
                ttl_seconds=request.ttl_seconds,
            )
            session = CaptureSession(
                request=request,
                capture_dir=capture_dir,
                started_at_unix=time.time(),
                deadline_monotonic=time.monotonic() + request.ttl_seconds,
            )
            self.sessions[request.capture_id] = session
            try:
                validated: list[tuple[Any, dict[str, Any]]] = []
                for collector_request in request.collectors:
                    if collector_request.name not in self.config.enabled_collectors:
                        raise ValueError(f"collector is disabled: {collector_request.name}")
                    collector = self.registry.get(collector_request.name)
                    if collector is None:
                        raise ValueError(f"collector is not registered: {collector_request.name}")
                    validated.append((collector, collector_request.options))
                if len(validated) <= 1:
                    for collector, options in validated:
                        session.collectors.append(collector.start(context, options))
                else:
                    started_by_idx: dict[int, RunningCollector] = {}
                    first_error: Exception | None = None
                    with ThreadPoolExecutor(max_workers=len(validated)) as executor:
                        futures = [
                            (idx, executor.submit(collector.start, context, options))
                            for idx, (collector, options) in enumerate(validated)
                        ]
                        for idx, future in futures:
                            try:
                                started_by_idx[idx] = future.result()
                            except Exception as exc:
                                if first_error is None:
                                    first_error = exc
                    for idx in sorted(started_by_idx):
                        session.collectors.append(started_by_idx[idx])
                    if first_error is not None:
                        raise first_error
                self._write_state(session)
            except Exception as exc:
                session.error = str(exc)
                self._stop_session(session, final_status="failed")
                raise
            return self.status(request.capture_id)

    def stop(self, capture_id: str) -> dict[str, Any]:
        with self.lock:
            session = self._session(capture_id)
            if session.status == "active":
                self._stop_session(session, final_status="complete")
            return self.status(capture_id)

    def status(self, capture_id: str) -> dict[str, Any]:
        session = self._session(capture_id)
        return {
            "protocol_version": PROTOCOL_VERSION,
            "node": self.node_identity(),
            "capture_id": session.request.capture_id,
            "trace_tokens": list(session.request.trace_tokens),
            "status": session.status,
            "started_at_unix": session.started_at_unix,
            "finished_at_unix": session.finished_at_unix,
            "collector_names": [collector.name for collector in session.collectors],
            "artifacts": [asdict(artifact) for artifact in session.artifacts],
            "error": session.error,
        }

    def archive(self, capture_id: str) -> Path:
        with self.lock:
            session = self._session(capture_id)
            if session.status == "active":
                raise ValueError("capture must be stopped before downloading its archive")
            archive_path = self.config.spool_dir / f"{capture_id}.tar.gz"
            if archive_path.exists():
                if archive_path.stat().st_size > self.config.max_archive_bytes:
                    raise ValueError("capture archive exceeds the configured size limit")
                return archive_path
            self._require_spool_capacity(
                self.config.max_archive_bytes,
                protect_capture_ids=frozenset({capture_id}),
            )
            # Terminal captures are immutable. Publish only a complete archive,
            # and never truncate an inode a concurrent download may be reading.
            temporary_path = archive_path.with_suffix(".gz.partial")
            try:
                with tarfile.open(temporary_path, "w:gz", compresslevel=1) as archive:
                    archive.add(session.capture_dir, arcname=capture_id)
                if temporary_path.stat().st_size > self.config.max_archive_bytes:
                    raise ValueError("capture archive exceeds the configured size limit")
                temporary_path.replace(archive_path)
            finally:
                temporary_path.unlink(missing_ok=True)
            return archive_path

    def delete(self, capture_id: str) -> dict[str, Any]:
        with self.lock:
            session = self._session(capture_id)
            if session.status == "active":
                raise ValueError("capture must be stopped before it can be deleted")
            archive_path = self.config.spool_dir / f"{capture_id}.tar.gz"
            shutil.rmtree(session.capture_dir)
            archive_path.unlink(missing_ok=True)
            del self.sessions[capture_id]
            return {
                "protocol_version": PROTOCOL_VERSION,
                "node": self.node_identity(),
                "capture_id": capture_id,
                "status": "deleted",
            }

    def node_identity(self) -> dict[str, str]:
        return {
            "node_id": self.config.node_id,
            "logical_region": self.config.logical_region,
            "node_role": self.config.node_role,
            "database_endpoint": self.config.database_endpoint,
        }

    def health(self) -> dict[str, Any]:
        with self.lock:
            active = sum(session.status == "active" for session in self.sessions.values())
        spool_usage = directory_size_bytes(self.config.spool_dir)
        hook_configured = "postgres_hook_events" in self.config.enabled_collectors
        hook_status = (
            read_hook_queue_status(self.config.postgres_hook_spool_dir)
            if hook_configured and self.config.postgres_hook_spool_dir is not None
            else None
        )
        hook_window: dict[str, Any] | None = None
        hook_capabilities: dict[str, Any] | None = None
        hook_control_error: str | None = None
        if hook_configured and hook_status is not None:
            try:
                try:
                    combined = postgres_control_json(
                        self.config,
                        self.config.allowed_databases[0],
                        "SELECT jsonb_build_object("
                        "'window', citracer_capture_window_status()::jsonb, "
                        "'capabilities', citracer_capture_capabilities()::jsonb"
                        ")::text",
                        application_name="citracer_control_health",
                    )
                    if isinstance(combined.get("window"), dict):
                        hook_window = combined["window"]
                        capabilities = combined.get("capabilities")
                        hook_capabilities = capabilities if isinstance(capabilities, dict) else None
                    else:
                        hook_window = combined
                except (OSError, RuntimeError, ValueError):
                    # Extension versions before 0.9 only support candidate windows.
                    hook_window = postgres_control_json(
                        self.config,
                        self.config.allowed_databases[0],
                        "SELECT citracer_capture_window_status()",
                        application_name="citracer_control_health",
                    )
                    hook_capabilities = None
            except (OSError, RuntimeError, ValueError) as exc:
                hook_control_error = str(exc)
        hook_available = hook_configured and hook_status is not None and hook_window is not None
        return {
            "protocol_version": PROTOCOL_VERSION,
            "status": "ok",
            "node": self.node_identity(),
            "active_capture_count": active,
            "limits": {
                "max_capture_seconds": self.config.max_capture_seconds,
                "max_broad_capture_seconds": self.config.max_broad_capture_seconds,
                "max_request_bytes": self.config.max_request_bytes,
                "max_archive_bytes": self.config.max_archive_bytes,
                "max_spool_bytes": self.config.max_spool_bytes,
            },
            "spool": {
                "usage_bytes": spool_usage,
                "available_budget_bytes": max(
                    self.config.max_spool_bytes - spool_usage,
                    0,
                ),
            },
            "enabled_collectors": sorted(self.config.enabled_collectors),
            "hook_capture": {
                "available": hook_available,
                "extension_loaded_at_postmaster_start": hook_available,
                "transport": "local_queue_spool_then_controller_pull",
                "activation_modes": (
                    ["session_trace"]
                    + (
                        ["propagated_trace"]
                        if bool((hook_capabilities or {}).get("exact_citus_trace_acceptance"))
                        else []
                    )
                    + ["window_citus"]
                    + (
                        ["window_untraced", "window_all"]
                        if self.config.allow_broad_capture_windows
                        else []
                    )
                    if hook_available
                    else []
                ),
                "broad_windows_enabled": self.config.allow_broad_capture_windows,
                "queue_status_sample": hook_status,
                "capture_window": hook_window,
                "capabilities": hook_capabilities,
                "control_error": hook_control_error,
            },
            "sampled_at_unix": time.time(),
            "sampled_at_monotonic": time.monotonic(),
        }

    def hardware_inventory(self) -> dict[str, Any]:
        return collect_hardware_inventory(self.node_identity())

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            for session in self.sessions.values():
                if session.status == "active":
                    session.error = "agent_shutdown"
                    self._stop_session(session, final_status="aborted")
        self.reaper.join(timeout=2.0)

    def _session(self, capture_id: str) -> CaptureSession:
        try:
            return self.sessions[capture_id]
        except KeyError as exc:
            raise KeyError(f"unknown capture: {capture_id}") from exc

    def _require_spool_capacity(
        self,
        reserve_bytes: int,
        *,
        protect_capture_ids: frozenset[str] = frozenset(),
    ) -> None:
        self.prune_spool(
            reserve_bytes=reserve_bytes,
            protect_capture_ids=protect_capture_ids,
        )
        usage = directory_size_bytes(self.config.spool_dir)
        if usage > self.config.max_spool_bytes - reserve_bytes:
            raise ValueError(
                "agent spool budget exhausted; download and delete completed captures "
                "or increase max_spool_bytes"
            )

    def prune_spool(
        self,
        *,
        reserve_bytes: int = 0,
        protect_capture_ids: set[str] | frozenset[str] = frozenset(),
        now_unix: float | None = None,
        clean_partial_archives: bool = False,
    ) -> dict[str, Any]:
        with self.lock:
            now = float(now_unix) if now_unix is not None else time.time()
            protected = frozenset(protect_capture_ids)
            evicted_capture_ids: list[str] = []
            removed_orphan_files: list[str] = []
            freed_bytes = 0

            stale_partial_age = max(300.0, self.config.max_capture_seconds)
            for candidate in sorted(self.config.spool_dir.iterdir(), key=lambda item: item.name):
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                if candidate.name.endswith(".tar.gz.partial"):
                    try:
                        stat = candidate.stat()
                    except FileNotFoundError:
                        continue
                    if clean_partial_archives or (now - stat.st_mtime) > stale_partial_age:
                        candidate.unlink(missing_ok=True)
                        removed_orphan_files.append(candidate.name)
                        freed_bytes += stat.st_size
                elif candidate.name.endswith(".tar.gz"):
                    cid = candidate.name[:-7]
                    if (
                        IDENTIFIER_RE.fullmatch(cid)
                        and cid not in protected
                        and cid not in self.sessions
                        and not (self.config.spool_dir / cid).exists()
                    ):
                        try:
                            size = candidate.stat().st_size
                        except FileNotFoundError:
                            size = 0
                        candidate.unlink(missing_ok=True)
                        removed_orphan_files.append(candidate.name)
                        freed_bytes += size

            def terminal_timestamp(session: CaptureSession) -> float:
                if session.finished_at_unix is not None:
                    return session.finished_at_unix
                return session.started_at_unix

            def evict_session(capture_id: str, session: CaptureSession) -> int:
                archive_path = self.config.spool_dir / f"{capture_id}.tar.gz"
                reclaimed = directory_size_bytes(session.capture_dir)
                try:
                    if archive_path.is_file():
                        reclaimed += archive_path.stat().st_size
                except FileNotFoundError:
                    pass
                shutil.rmtree(session.capture_dir, ignore_errors=True)
                archive_path.unlink(missing_ok=True)
                self.sessions.pop(capture_id, None)
                return reclaimed

            terminal_candidates = sorted(
                (
                    (cid, session)
                    for cid, session in self.sessions.items()
                    if session.status != "active" and cid not in protected
                ),
                key=lambda item: (terminal_timestamp(item[1]), item[0]),
            )

            retention = self.config.terminal_capture_retention_seconds
            survivors: list[tuple[str, CaptureSession]] = []
            if retention is not None:
                cutoff = now - retention
                for cid, session in terminal_candidates:
                    if terminal_timestamp(session) < cutoff:
                        freed_bytes += evict_session(cid, session)
                        evicted_capture_ids.append(cid)
                    else:
                        survivors.append((cid, session))
            else:
                survivors = terminal_candidates

            budget = self.config.max_spool_bytes - max(0, reserve_bytes)
            usage = directory_size_bytes(self.config.spool_dir)
            if usage > budget and survivors:
                for cid, session in survivors:
                    if usage <= budget:
                        break
                    freed_bytes += evict_session(cid, session)
                    evicted_capture_ids.append(cid)
                    usage = directory_size_bytes(self.config.spool_dir)

            return {
                "evicted_capture_ids": evicted_capture_ids,
                "removed_orphan_files": removed_orphan_files,
                "freed_bytes": freed_bytes,
            }

    def _stop_session(self, session: CaptureSession, *, final_status: str) -> None:
        artifacts: list[Artifact] = []
        errors: list[str] = []
        ordered = list(reversed(session.collectors))
        if len(ordered) <= 1:
            for collector in ordered:
                try:
                    artifacts.extend(collector.stop())
                except CollectorStopError as exc:
                    artifacts.extend(exc.artifacts)
                    errors.append(f"{collector.name}: {exc}")
                except Exception as exc:  # keep stopping remaining collectors
                    errors.append(f"{collector.name}: {exc}")
        else:
            def stop_one(collector: RunningCollector) -> tuple[list[Artifact], str | None]:
                try:
                    return list(collector.stop()), None
                except CollectorStopError as exc:
                    return list(exc.artifacts), f"{collector.name}: {exc}"
                except Exception as exc:
                    return [], f"{collector.name}: {exc}"

            with ThreadPoolExecutor(max_workers=len(ordered)) as executor:
                futures = [executor.submit(stop_one, collector) for collector in ordered]
                for future in futures:
                    coll_artifacts, coll_error = future.result()
                    artifacts.extend(coll_artifacts)
                    if coll_error is not None:
                        errors.append(coll_error)
        session.artifacts = sorted(artifacts, key=lambda item: item.relative_path)
        session.finished_at_unix = time.time()
        if errors:
            session.error = "; ".join(filter(None, [session.error, *errors]))
            session.status = "failed"
        else:
            session.status = final_status
        self._write_state(session)

    def _write_state(self, session: CaptureSession) -> None:
        write_json(
            session.capture_dir / "capture-manifest.json", self.status(session.request.capture_id)
        )

    def _reap_expired(self) -> None:
        while not self.closed.wait(0.25):
            with self.lock:
                now = time.monotonic()
                for session in list(self.sessions.values()):
                    if session.status == "active" and now >= session.deadline_monotonic:
                        session.error = "capture_ttl_expired"
                        self._stop_session(session, final_status="expired")
                self.prune_spool()

    def _recover_sessions(self) -> None:
        for capture_dir in sorted(self.config.spool_dir.iterdir()):
            if not capture_dir.is_dir() or not IDENTIFIER_RE.fullmatch(capture_dir.name):
                continue
            manifest_path = capture_dir / "capture-manifest.json"
            try:
                value = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(value, dict):
                continue
            capture_id = str(value.get("capture_id") or capture_dir.name)
            if capture_id != capture_dir.name or not IDENTIFIER_RE.fullmatch(capture_id):
                continue
            collector_names = tuple(
                str(name)
                for name in value.get("collector_names") or []
                if str(name) in self.registry
            )
            request = CaptureRequest(
                capture_id=capture_id,
                trace_tokens=tuple(
                    str(item)
                    for item in value.get("trace_tokens") or []
                    if IDENTIFIER_RE.fullmatch(str(item))
                ),
                collectors=tuple(
                    CollectorRequest(name=name, options={}) for name in collector_names
                ),
                ttl_seconds=1.0,
            )
            original_status = str(value.get("status") or "failed")
            if original_status not in {"active", "complete", "failed", "aborted", "expired"}:
                original_status = "failed"
            interrupted = original_status == "active"
            error = str(value.get("error") or "") or None
            if interrupted:
                error = "; ".join(
                    filter(None, [error, "agent_restart_recovered_active_capture"])
                )
                if "postgres_hook_events" in collector_names:
                    window_id = (
                        request.trace_tokens[0]
                        if len(request.trace_tokens) == 1
                        else capture_id
                    )
                    try:
                        stop_status = postgres_control_json(
                            self.config,
                            self.config.allowed_databases[0],
                            "SELECT citracer_capture_window_stop("
                            f"'{window_id}'"
                            ")",
                            application_name=f"citracer_control_{window_id}",
                        )
                        recover_hook_events(
                            self.config,
                            window_id,
                            capture_dir,
                            stop_status,
                        )
                    except (OSError, RuntimeError, ValueError) as exc:
                        error = "; ".join(
                            filter(None, [error, f"capture_window_recovery_failed: {exc}"])
                        )
            artifacts = recovered_artifacts(capture_dir, value)
            session = CaptureSession(
                request=request,
                capture_dir=capture_dir,
                started_at_unix=float(value.get("started_at_unix") or time.time()),
                deadline_monotonic=0.0,
                status="aborted" if interrupted else original_status,
                finished_at_unix=(
                    time.time()
                    if interrupted
                    else optional_float(value.get("finished_at_unix"))
                ),
                artifacts=artifacts,
                error=error,
            )
            self.sessions[capture_id] = session
            if interrupted:
                self._write_state(session)
        self.prune_spool(clean_partial_archives=True)


def recovered_artifacts(
    capture_dir: Path, manifest: dict[str, Any]
) -> list[Artifact]:
    restored: list[Artifact] = []
    for item in manifest.get("artifacts") or []:
        if not isinstance(item, dict):
            continue
        relative = str(item.get("relative_path") or "")
        path = capture_dir / relative
        if not relative or not path.is_file():
            continue
        restored.append(
            Artifact(
                collector=str(item.get("collector") or "recovered"),
                relative_path=relative,
                media_type=str(item.get("media_type") or "application/octet-stream"),
                size_bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        )
    known = {item.relative_path for item in restored}
    for path in sorted(capture_dir.rglob("*")):
        if not path.is_file() or path.name == "capture-manifest.json":
            continue
        relative = str(path.relative_to(capture_dir))
        if relative in known:
            continue
        restored.append(
            artifact_for(
                "recovered",
                path,
                capture_dir,
                recovered_media_type(path),
            )
        )
    return sorted(restored, key=lambda item: item.relative_path)


def recover_hook_events(
    config: NodeAgentConfig,
    capture_id: str,
    capture_dir: Path,
    stop_status: dict[str, Any],
) -> None:
    source = config.postgres_hook_spool_dir
    if source is None or not source.is_dir():
        raise RuntimeError("PostgreSQL hook spool is unavailable during recovery")
    drain = wait_for_hook_queue(
        source,
        sampled_after=time.time(),
        timeout_seconds=2.0,
    )
    candidates = [
        *legacy_hook_event_paths(source),
        *sorted(source.glob("citracer-batch-*.jsonl")),
    ]
    inspected_size = sum(path.stat().st_size for path in candidates)
    selected: list[dict[str, Any]] = []
    invalid: list[dict[str, str]] = []
    selected_size = 0
    for path in candidates:
        records, errors = read_hook_event_file(path)
        invalid.extend(errors)
        for source_ref, event in records:
            if not isinstance(event, dict) or event.get("source") != "postgres_executor_hook":
                continue
            if (
                str(event.get("capture_window_id") or "") != capture_id
                and str(event.get("trace_id") or "") != capture_id
            ):
                continue
            try:
                document = hook_event_document(event)
            except ValueError as exc:
                invalid.append({"file": source_ref, "error": str(exc)})
                continue
            document_size = len(
                json.dumps(document, separators=(",", ":")).encode("utf-8")
            ) + 1
            if selected_size + document_size > config.max_archive_bytes:
                raise RuntimeError("recovered hook events exceed the node archive limit")
            selected_size += document_size
            selected.append(document)
    write_json(
        capture_dir / "postgres-hook-events.json",
        {
            "source": str(source),
            "mode": config.node_role,
            "activation": {
                "mode": "recovered_after_agent_restart",
                "stop": stop_status,
            },
            "candidate_file_count": len(candidates),
            "candidate_batch_count": sum(path.suffix == ".jsonl" for path in candidates),
            "inspected_size_bytes": inspected_size,
            "parsed_document_count": len(selected),
            "selected_document_count": len(selected),
            "selected_size_bytes": selected_size,
            "queue_status_before": None,
            "queue_status_after": read_hook_queue_status(source),
            "queue_drain_status": drain,
            "queue_status_delta": None,
            "invalid_events": invalid,
            "cleanup": {"requested": False, "removed": [], "errors": []},
            "recovered_after_agent_restart": True,
            "documents": selected,
        },
    )


def recovered_media_type(path: Path) -> str:
    return {
        ".json": "application/json",
        ".jsonl": "application/x-ndjson",
        ".log": "text/plain",
        ".txt": "text/plain",
    }.get(path.suffix.lower(), "application/octet-stream")


def optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def directory_size_bytes(path: Path) -> int:
    total = 0
    for candidate in path.rglob("*"):
        try:
            if candidate.is_file():
                total += candidate.stat().st_size
        except FileNotFoundError:
            continue
    return total
