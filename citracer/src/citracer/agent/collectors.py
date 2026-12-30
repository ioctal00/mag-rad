from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import socket
import subprocess
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citracer.agent.citus_json import decode_explain_plan_payload
from citracer.agent.config import NodeAgentConfig
from citracer.agent.postgres_logs import extract_auto_explain_documents, select_documents
from citracer.core.sql import trace_application_name, trace_identity_matches


@dataclass(frozen=True)
class CollectorContext:
    config: NodeAgentConfig
    capture_id: str
    trace_tokens: tuple[str, ...]
    capture_dir: Path
    ttl_seconds: float = 900.0


@dataclass(frozen=True)
class Artifact:
    collector: str
    relative_path: str
    media_type: str
    size_bytes: int
    sha256: str


class RunningCollector(ABC):
    name: str

    @abstractmethod
    def stop(self) -> list[Artifact]:
        raise NotImplementedError


class CollectorStopError(RuntimeError):
    def __init__(self, message: str, artifacts: list[Artifact]) -> None:
        super().__init__(message)
        self.artifacts = artifacts


class Collector(ABC):
    name: str

    @abstractmethod
    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        raise NotImplementedError


class ClockCollector(Collector):
    name = "clock"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(options, set(), self.name)
        path = context.capture_dir / "clock.json"
        return RunningClock(path, context.capture_dir)


class RunningClock(RunningCollector):
    name = "clock"

    def __init__(self, path: Path, capture_dir: Path) -> None:
        self.path = path
        self.capture_dir = capture_dir
        self.started_at_unix = time.time()
        self.started_at_monotonic = time.monotonic()

    def stop(self) -> list[Artifact]:
        finished_at_unix = time.time()
        payload = {
            "started_at_unix": self.started_at_unix,
            "finished_at_unix": finished_at_unix,
            "duration_ms": (time.monotonic() - self.started_at_monotonic) * 1000.0,
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
        }
        write_json(self.path, payload)
        return [artifact_for(self.name, self.path, self.capture_dir, "application/json")]


class PostgresActivityCollector(Collector):
    name = "postgres_activity"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(
            options,
            {"mode", "database", "interval_seconds", "include_query_text"},
            self.name,
        )
        mode = str(options.get("mode") or context.config.node_role)
        if mode not in {"regional", "worker", "gac"}:
            raise ValueError("postgres_activity mode must be gac, regional, or worker")
        database = context.config.validate_database(str(options.get("database") or "postgres"))
        interval = float(options.get("interval_seconds", 0.05))
        if not 0.01 <= interval <= 5.0:
            raise ValueError("postgres_activity interval_seconds must be between 0.01 and 5")
        if mode in {"gac", "regional"} and not context.trace_tokens:
            raise ValueError(f"{mode} activity capture requires at least one trace token")

        output = context.capture_dir / "postgres-activity.jsonl"
        error = context.capture_dir / "postgres-activity.stderr"
        output_handle = output.open("w", encoding="utf-8")
        error_handle = error.open("w", encoding="utf-8")
        sql = activity_sql(
            mode,
            context.trace_tokens,
            include_query_text=bool(options.get("include_query_text", False)),
        )
        script = (
            f"PREPARE citracer_activity_sample AS {sql.rstrip(';')};\n"
            f"EXECUTE citracer_activity_sample\n"
            f"\\watch {interval:.6f}\n"
        )
        command = [
            *context.config.postgres_command,
            "-X",
            "-qAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            database,
        ]
        env = {
            **os.environ,
            "PGAPPNAME": f"citracer_agent_{uuid.uuid4().hex[:12]}",
            "PGOPTIONS": "-c auto_explain.log_min_duration=-1 -c citracer.enabled=off",
        }
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=output_handle,
            stderr=error_handle,
            text=True,
            env=env,
            start_new_session=True,
        )
        assert process.stdin is not None
        process.stdin.write(script)
        process.stdin.close()
        deadline = time.monotonic() + min(interval, 0.05)
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                if output.stat().st_size > 0:
                    break
            except OSError:
                pass
            time.sleep(0.005)
        if process.poll() is not None:
            output_handle.close()
            error_handle.close()
            detail = error.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"postgres activity collector failed to start: {detail.strip()}")
        return RunningProcessCollector(
            self.name,
            process,
            output_handle,
            error_handle,
            context.capture_dir,
            [(output, "application/x-ndjson"), (error, "text/plain")],
        )


class PostgresLogCollector(Collector):
    name = "postgres_log"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(options, {"source"}, self.name)
        source = str(options.get("source") or "postgres")
        path = context.config.log_source(source)
        stat = path.stat()
        return RunningLogSlice(
            source_path=path,
            source_name=source,
            start_offset=stat.st_size,
            start_inode=stat.st_ino,
            capture_dir=context.capture_dir,
            max_bytes=context.config.max_archive_bytes,
        )


class PostgresAutoExplainCollector(Collector):
    name = "postgres_auto_explain"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(options, {"source", "mode", "retain_raw"}, self.name)
        source = str(options.get("source") or "postgres")
        mode = str(options.get("mode") or context.config.node_role)
        if mode not in {"gac", "regional", "worker", "all"}:
            raise ValueError("postgres_auto_explain mode must be gac, regional, worker, or all")
        if mode in {"gac", "regional"} and not context.trace_tokens:
            raise ValueError(f"{mode} auto_explain capture requires trace tokens")
        source_path = context.config.log_source(source)
        stat = source_path.stat()
        return RunningAutoExplain(
            source_path=source_path,
            source_name=source,
            start_offset=stat.st_size,
            start_inode=stat.st_ino,
            capture_dir=context.capture_dir,
            max_bytes=context.config.max_archive_bytes,
            mode=mode,
            trace_tokens=context.trace_tokens,
            retain_raw=bool(options.get("retain_raw", False)),
        )


class PostgresHookEventCollector(Collector):
    name = "postgres_hook_events"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(
            options,
            {"mode", "consume", "flush_wait_seconds", "activation", "database"},
            self.name,
        )
        mode = str(options.get("mode") or context.config.node_role)
        if mode not in {"gac", "regional", "worker", "all"}:
            raise ValueError("postgres_hook_events mode must be gac, regional, worker, or all")
        if mode in {"gac", "regional"} and not context.trace_tokens:
            raise ValueError(f"{mode} hook capture requires trace tokens")
        source = context.config.postgres_hook_spool_dir
        if source is None:
            raise ValueError("postgres_hook_spool_dir is not configured")
        if not source.is_dir():
            raise ValueError(f"PostgreSQL hook spool directory does not exist: {source}")
        consume = bool(options.get("consume", False))
        initial_event_names = frozenset(path.name for path in legacy_hook_event_paths(source))
        initial_batch_names = frozenset(path.name for path in source.glob("citracer-batch-*.jsonl"))
        stale_tmp_names = (
            stale_hook_temp_batch_names(source, min_age_seconds=60.0)
            if consume
            else frozenset()
        )
        prior_consumable_names = initial_batch_names | initial_event_names | stale_tmp_names
        pre_start_cleanup = {
            "requested": consume,
            "removed": [],
            "removed_size_bytes": 0,
            "errors": [],
        }
        if consume and prior_consumable_names:
            pre_start_cleanup = remove_prior_hook_batches(source, prior_consumable_names)
            if pre_start_cleanup["errors"]:
                raise ValueError(
                    "could not remove prior PostgreSQL hook batches before capture: "
                    f"{pre_start_cleanup['errors']}"
                )
            initial_batch_names = frozenset()
            initial_event_names = frozenset()
        initial_queue_status = read_hook_queue_status(source)
        if (
            consume
            and pre_start_cleanup["removed"]
            and bool((initial_queue_status or {}).get("spool_guard_active"))
        ):
            initial_queue_status = wait_for_hook_spool_guard_clear(source, timeout_seconds=3.0)
        if bool((initial_queue_status or {}).get("spool_guard_active")):
            raise ValueError(
                "PostgreSQL hook spool guard is active; clear retained batches or "
                "restore the configured free-space reserve before starting a capture"
            )
        activation = str(options.get("activation") or "observe")
        if activation not in {
            "observe",
            "session_trace",
            "propagated_trace",
            "window_untraced",
            "window_citus",
            "window_all",
        }:
            raise ValueError(
                "postgres_hook_events activation must be observe, session_trace, "
                "propagated_trace, window_untraced, window_citus, or window_all"
            )
        database = context.config.validate_database(str(options.get("database") or "postgres"))
        flush_wait_seconds = float(options.get("flush_wait_seconds", 2.0))
        if not 0.0 <= flush_wait_seconds <= 30.0:
            raise ValueError("flush_wait_seconds must be between 0 and 30")
        window_control: PostgresCaptureWindow | None = None
        if activation.startswith("window_") or activation in {
            "session_trace",
            "propagated_trace",
        }:
            if (
                activation in {"window_untraced", "window_all"}
                and not context.config.allow_broad_capture_windows
            ):
                raise ValueError(
                    "broad PostgreSQL hook capture windows are disabled; set "
                    "allow_broad_capture_windows only on controlled regional/worker nodes"
                )
            if len(context.trace_tokens) != 1:
                raise ValueError("a hook capture scope requires exactly one trace token")
            window_control = PostgresCaptureWindow(
                config=context.config,
                database=database,
                capture_id=context.trace_tokens[0],
                ttl_seconds=max(
                    1,
                    min(
                        int(
                            context.config.max_broad_capture_seconds
                            if activation in {"window_untraced", "window_all"}
                            else context.config.max_capture_seconds
                        ),
                        int(context.ttl_seconds + 1),
                    ),
                ),
                include_untraced=activation in {"window_untraced", "window_all"},
                include_citus_internal=activation in {"window_citus", "window_all"},
            )
            window_control.start()
        return RunningHookEvents(
            source_path=source,
            initial_event_names=initial_event_names,
            initial_batch_names=initial_batch_names,
            initial_queue_status=initial_queue_status,
            capture_dir=context.capture_dir,
            max_bytes=context.config.max_archive_bytes,
            mode=mode,
            trace_tokens=context.trace_tokens,
            consume=consume,
            pre_start_cleanup=pre_start_cleanup,
            flush_wait_seconds=flush_wait_seconds,
            activation=activation,
            window_control=window_control,
        )


class RunningLogSlice(RunningCollector):
    name = "postgres_log"

    def __init__(
        self,
        *,
        source_path: Path,
        source_name: str,
        start_offset: int,
        start_inode: int,
        capture_dir: Path,
        max_bytes: int,
    ) -> None:
        self.source_path = source_path
        self.source_name = source_name
        self.start_offset = start_offset
        self.start_inode = start_inode
        self.capture_dir = capture_dir
        self.max_bytes = max_bytes

    def stop(self) -> list[Artifact]:
        stat = self.source_path.stat()
        if stat.st_ino != self.start_inode or stat.st_size < self.start_offset:
            raise RuntimeError("configured PostgreSQL log rotated during capture")
        size = stat.st_size - self.start_offset
        if size > self.max_bytes:
            raise RuntimeError(f"bounded PostgreSQL log slice exceeds {self.max_bytes} bytes")
        output = self.capture_dir / f"postgres-log-{self.source_name}.log"
        with self.source_path.open("rb") as source, output.open("wb") as target:
            source.seek(self.start_offset)
            target.write(source.read(size))
        metadata = self.capture_dir / f"postgres-log-{self.source_name}.json"
        write_json(
            metadata,
            {
                "source": self.source_name,
                "start_offset": self.start_offset,
                "end_offset": stat.st_size,
                "size_bytes": size,
                "rotation_detected": False,
            },
        )
        return [
            artifact_for(self.name, output, self.capture_dir, "text/plain"),
            artifact_for(self.name, metadata, self.capture_dir, "application/json"),
        ]


class RunningAutoExplain(RunningCollector):
    name = "postgres_auto_explain"

    def __init__(
        self,
        *,
        source_path: Path,
        source_name: str,
        start_offset: int,
        start_inode: int,
        capture_dir: Path,
        max_bytes: int,
        mode: str,
        trace_tokens: tuple[str, ...],
        retain_raw: bool,
    ) -> None:
        self.source_path = source_path
        self.source_name = source_name
        self.start_offset = start_offset
        self.start_inode = start_inode
        self.capture_dir = capture_dir
        self.max_bytes = max_bytes
        self.mode = mode
        self.trace_tokens = trace_tokens
        self.retain_raw = retain_raw

    def stop(self) -> list[Artifact]:
        stat = self.source_path.stat()
        if stat.st_ino != self.start_inode or stat.st_size < self.start_offset:
            raise RuntimeError("configured PostgreSQL log rotated during capture")
        size = stat.st_size - self.start_offset
        if size > self.max_bytes:
            raise RuntimeError(f"bounded PostgreSQL log slice exceeds {self.max_bytes} bytes")
        with self.source_path.open("rb") as source:
            source.seek(self.start_offset)
            text = source.read(size).decode("utf-8", errors="replace")
        all_documents = extract_auto_explain_documents(text)
        documents = select_documents(
            all_documents,
            mode=self.mode,
            trace_tokens=self.trace_tokens,
        )
        output = self.capture_dir / f"auto-explain-{self.source_name}.json"
        write_json(
            output,
            {
                "source": self.source_name,
                "mode": self.mode,
                "window_size_bytes": size,
                "parsed_document_count": len(all_documents),
                "selected_document_count": len(documents),
                "documents": documents,
            },
        )
        artifacts = [artifact_for(self.name, output, self.capture_dir, "application/json")]
        if self.retain_raw:
            raw_path = self.capture_dir / f"postgres-log-{self.source_name}.log"
            raw_path.write_text(text, encoding="utf-8")
            artifacts.append(artifact_for(self.name, raw_path, self.capture_dir, "text/plain"))
        return artifacts


class RunningHookEvents(RunningCollector):
    name = "postgres_hook_events"

    def __init__(
        self,
        *,
        source_path: Path,
        initial_event_names: frozenset[str],
        initial_batch_names: frozenset[str],
        initial_queue_status: dict[str, Any] | None,
        capture_dir: Path,
        max_bytes: int,
        mode: str,
        trace_tokens: tuple[str, ...],
        consume: bool,
        pre_start_cleanup: dict[str, Any],
        flush_wait_seconds: float,
        activation: str,
        window_control: PostgresCaptureWindow | None,
    ) -> None:
        self.source_path = source_path
        self.initial_event_names = initial_event_names
        self.initial_batch_names = initial_batch_names
        self.initial_queue_status = initial_queue_status
        self.capture_dir = capture_dir
        self.max_bytes = max_bytes
        self.mode = mode
        self.trace_tokens = trace_tokens
        self.consume = consume
        self.pre_start_cleanup = pre_start_cleanup
        self.activation = activation
        self.window_control = window_control
        self.flush_wait_seconds = flush_wait_seconds

    def stop(self) -> list[Artifact]:
        activation_stop: dict[str, Any] | None = None
        if self.window_control is not None:
            try:
                activation_stop = self.window_control.stop()
            except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
                activation_stop = {"status": "stop_failed", "error": str(exc)}
        stop_requested_at = time.time()
        drain_status = wait_for_hook_queue(
            self.source_path,
            sampled_after=stop_requested_at,
            timeout_seconds=self.flush_wait_seconds,
        )
        event_candidates = [
            path
            for path in legacy_hook_event_paths(self.source_path)
            if path.name not in self.initial_event_names
        ]
        batch_candidates = [
            path
            for path in sorted(self.source_path.glob("citracer-batch-*.jsonl"))
            if path.name not in self.initial_batch_names
        ]
        candidates = [*event_candidates, *batch_candidates]
        inspected_size = sum(path.stat().st_size for path in candidates)

        observed_record_count = 0
        parsed_count = 0
        rejected_foreign_count = 0
        invalid_record_count = 0
        selected_size = 0
        selected_json: list[str] = []
        selected_lifecycle_json: list[str] = []
        consumable_paths: list[Path] = []
        retained_invalid_paths: list[str] = []
        invalid: list[dict[str, str]] = []
        for path in candidates:
            records, file_errors = read_hook_event_file(path)
            invalid.extend(file_errors)
            path_is_valid = not file_errors
            for source_ref, event in records:
                observed_record_count += 1
                if not isinstance(event, dict) or event.get("source") not in {
                    "postgres_executor_hook",
                    "postgres_executor_lifecycle",
                }:
                    invalid.append({"file": source_ref, "error": "unsupported event document"})
                    invalid_record_count += 1
                    path_is_valid = False
                    continue
                try:
                    document = (
                        hook_lifecycle_document(event)
                        if event.get("source") == "postgres_executor_lifecycle"
                        else hook_event_document(event)
                    )
                except ValueError as exc:
                    invalid.append({"file": source_ref, "error": str(exc)})
                    invalid_record_count += 1
                    path_is_valid = False
                    continue
                parsed_count += 1
                if hook_document_selected(
                    document,
                    self.mode,
                    self.trace_tokens,
                    require_capture_membership=self.activation.startswith("window_"),
                    require_exact_trace_identity=self.activation == "propagated_trace",
                ):
                    encoded_document = json.dumps(document, separators=(",", ":"))
                    document_size = len(encoded_document.encode("utf-8")) + 1
                    if selected_size + document_size > self.max_bytes:
                        if self.consume:
                            for candidate_path in candidates:
                                try:
                                    candidate_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
                        raise RuntimeError(
                            "selected PostgreSQL hook events exceed capture limit of "
                            f"{self.max_bytes} bytes"
                        )
                    selected_size += document_size
                    if event.get("source") == "postgres_executor_lifecycle":
                        selected_lifecycle_json.append(encoded_document)
                    else:
                        selected_json.append(encoded_document)
                else:
                    rejected_foreign_count += 1
            if path_is_valid:
                consumable_paths.append(path)
            else:
                retained_invalid_paths.append(path.name)

        final_queue_status = read_hook_queue_status(self.source_path)

        cleanup = {
            "requested": self.consume,
            "removed": [],
            "retained_invalid": retained_invalid_paths,
            "errors": [],
        }
        if self.consume:
            # Candidate files are immutable publications from this collector's
            # exclusive capture interval. Selected records are already archived;
            # rejected records are deliberately out of scope for this capture.
            for path in sorted(set(consumable_paths)):
                try:
                    path.unlink(missing_ok=True)
                    cleanup["removed"].append(path.name)
                except OSError as exc:
                    cleanup["errors"].append(
                        {
                            "file": path.name,
                            "error": str(exc),
                        }
                    )

        output = self.capture_dir / "postgres-hook-events.json"
        queue_delta = hook_queue_status_delta(self.initial_queue_status, final_queue_status)
        # A status written after the file scan cannot prove that the scanned
        # batches already included the last events at stop time.
        if queue_delta is not None and self.flush_wait_seconds > 0 and not hook_queue_drained(
            drain_status, stop_requested_at
        ):
            queue_delta["drain_unconfirmed"] = True
        queue_slots = int(
            (final_queue_status or self.initial_queue_status or {}).get("queue_slots") or 0
        )
        capture_peak_depth = (
            int(activation_stop.get("peak_queue_depth") or 0)
            if isinstance(activation_stop, dict)
            else None
        )
        queue_pressure = {
            "measurement_scope": "capture_window",
            "peak_slot_depth": capture_peak_depth,
            "slot_capacity": queue_slots or None,
            "peak_capacity_ratio": (
                capture_peak_depth / queue_slots
                if capture_peak_depth is not None and queue_slots > 0
                else None
            ),
        }
        classification = {
            "observed_in_window": observed_record_count,
            "parsed_valid": parsed_count,
            "accepted_by_node_filter": len(selected_json) + len(selected_lifecycle_json),
            "rejected_as_foreign": rejected_foreign_count,
            "invalid_record_count": invalid_record_count,
            "parse_error_count": len(invalid) - invalid_record_count,
            "invariant_satisfied": observed_record_count
            == len(selected_json) + len(selected_lifecycle_json)
            + rejected_foreign_count + invalid_record_count,
        }
        transport_loss = hook_transport_loss_summary(queue_delta)
        metadata_json = json.dumps(
            {
                "source": str(self.source_path),
                "mode": self.mode,
                "activation": {
                    "mode": self.activation,
                    "start": (
                        self.window_control.started
                        if self.window_control is not None
                        else {"status": "session_or_observe"}
                    ),
                    "stop": activation_stop,
                },
                "candidate_file_count": len(event_candidates),
                "candidate_batch_count": len(batch_candidates),
                "inspected_size_bytes": inspected_size,
                "selected_size_bytes": selected_size,
                "parsed_document_count": parsed_count,
                "selected_document_count": len(selected_json),
                "selected_lifecycle_event_count": len(selected_lifecycle_json),
                "event_classification": classification,
                "queue_status_before": self.initial_queue_status,
                "queue_status_after": final_queue_status,
                "queue_drain_status": drain_status,
                "queue_status_delta": queue_delta,
                "queue_pressure": queue_pressure,
                "transport_loss": transport_loss,
                "invalid_events": invalid,
                "pre_start_cleanup": self.pre_start_cleanup,
                "cleanup": cleanup,
            },
            separators=(",", ":"),
        )
        with output.open("w", encoding="utf-8") as handle:
            handle.write(metadata_json[:-1])
            handle.write(',"documents":[')
            if selected_json:
                handle.write(",".join(selected_json))
            handle.write('],"lifecycle_events":[')
            if selected_lifecycle_json:
                handle.write(",".join(selected_lifecycle_json))
            handle.write("]}\n")
        artifacts = [artifact_for(self.name, output, self.capture_dir, "application/json")]
        stop_failed = isinstance(activation_stop, dict) and (
            activation_stop.get("status") == "stop_failed"
        )
        window_guard_exhausted = isinstance(activation_stop, dict) and bool(
            activation_stop.get("budget_exhausted")
        )
        queue_not_drained = (
            isinstance(drain_status, dict) and int(drain_status.get("depth") or 0) > 0
        )
        if stop_failed or window_guard_exhausted or queue_not_drained:
            reasons = []
            if stop_failed:
                reasons.append("capture window stop failed")
            if window_guard_exhausted:
                reason = str(activation_stop.get("stop_reason") or "capture guard")
                reasons.append(f"capture window stopped by {reason}")
            if queue_not_drained:
                reasons.append("hook queue did not drain before collection")
            raise CollectorStopError("; ".join(reasons), artifacts)
        return artifacts


class PostgresCaptureWindow:
    def __init__(
        self,
        *,
        config: NodeAgentConfig,
        database: str,
        capture_id: str,
        ttl_seconds: int,
        include_untraced: bool,
        include_citus_internal: bool,
    ) -> None:
        self.config = config
        self.database = database
        self.capture_id = capture_id
        self.ttl_seconds = ttl_seconds
        self.include_untraced = include_untraced
        self.include_citus_internal = include_citus_internal
        self.started: dict[str, Any] | None = None

    def start(self) -> dict[str, Any]:
        self.started = postgres_control_json(
            self.config,
            self.database,
            "SELECT citracer_capture_window_start("
            f"{sql_literal(self.capture_id)}, {self.ttl_seconds}, "
            f"{'true' if self.include_untraced else 'false'}, "
            f"{'true' if self.include_citus_internal else 'false'}"
            ")",
            application_name=f"citracer_control_{self.capture_id}",
        )
        return self.started

    def stop(self) -> dict[str, Any]:
        return postgres_control_json(
            self.config,
            self.database,
            f"SELECT citracer_capture_window_stop({sql_literal(self.capture_id)})",
            application_name=f"citracer_control_{self.capture_id}",
        )


def postgres_control_json(
    config: NodeAgentConfig,
    database: str,
    sql: str,
    *,
    application_name: str,
) -> dict[str, Any]:
    command = [
        *config.postgres_command,
        "-X",
        "-qAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        database,
        "-c",
        sql,
    ]
    completed = subprocess.run(
        command,
        text=True,
        capture_output=True,
        timeout=15.0,
        env={
            **os.environ,
            "PGAPPNAME": application_name,
            "PGOPTIONS": "-c auto_explain.log_min_duration=-1 -c citracer.enabled=off",
        },
    )
    if completed.returncode != 0:
        raise RuntimeError(f"PostgreSQL hook control failed: {completed.stderr.strip()}")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("PostgreSQL hook control returned no status")
    value = json.loads(lines[-1])
    if not isinstance(value, dict):
        raise RuntimeError("PostgreSQL hook control returned a non-object status")
    return value


HOOK_QUEUE_COUNTERS = (
    "enqueued",
    "dequeued",
    "persisted",
    "batches_written",
    "dropped_full",
    "dropped_oversize",
    "dropped_unavailable",
    "dropped_window_budget",
    "dropped_window_closed",
    "dropped_spool_guard",
    "spool_guard_trips",
    "write_failures",
    "events_lost_on_write",
    "target_enqueue_waits",
    "target_enqueue_wait_ms",
    "target_enqueue_timeouts",
)


def legacy_hook_event_paths(source: Path) -> list[Path]:
    return [
        path
        for path in sorted(source.glob("citracer-*.json"))
        if path.name != "citracer-status.json"
    ]


def stale_hook_temp_batch_names(
    source: Path, *, min_age_seconds: float = 60.0, now_unix: float | None = None
) -> frozenset[str]:
    now = float(now_unix) if now_unix is not None else time.time()
    stale: list[str] = []
    for path in sorted(source.glob(".citracer-batch-*.tmp")):
        try:
            if path.is_file() and not path.is_symlink() and (now - path.stat().st_mtime) > min_age_seconds:
                stale.append(path.name)
        except OSError:
            continue
    return frozenset(stale)


def read_hook_event_file(
    path: Path,
) -> tuple[list[tuple[str, dict[str, Any]]], list[dict[str, str]]]:
    records: list[tuple[str, dict[str, Any]]] = []
    errors: list[dict[str, str]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [], [{"file": path.name, "error": str(exc)}]

    if path.suffix == ".jsonl":
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            source_ref = f"{path.name}:{line_number}"
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append({"file": source_ref, "error": str(exc)})
                continue
            records.append((source_ref, event))
        return records, errors

    try:
        event = json.loads(text)
    except json.JSONDecodeError as exc:
        return [], [{"file": path.name, "error": str(exc)}]
    return [(path.name, event)], []


def read_hook_queue_status(source: Path) -> dict[str, Any] | None:
    path = source / "citracer-status.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def hook_queue_drained(status: dict[str, Any] | None, sampled_after: float) -> bool:
    if not status or type(status.get("depth")) is not int or status["depth"] != 0:
        return False
    sampled = status.get("sampled_at_unix")
    return (type(sampled) in (int, float) and math.isfinite(sampled)
            and sampled >= sampled_after)


def wait_for_hook_queue(
    source: Path, *, sampled_after: float, timeout_seconds: float
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_seconds
    status = read_hook_queue_status(source)
    while timeout_seconds > 0 and time.monotonic() < deadline:
        if hook_queue_drained(status, sampled_after):
            return status
        time.sleep(0.005)
        status = read_hook_queue_status(source)
    return status


def remove_prior_hook_batches(source: Path, names: frozenset[str]) -> dict[str, Any]:
    """Discard immutable batches that predate a new consuming capture.

    A batch present at the new capture boundary cannot belong to that capture.
    The controller supports one capture at a time, so retaining such batches
    indefinitely only consumes the extension spool and can trip its guard.
    """

    result: dict[str, Any] = {
        "requested": True,
        "removed": [],
        "removed_size_bytes": 0,
        "errors": [],
    }
    for name in sorted(names):
        path = source / name
        try:
            size = path.stat().st_size
            path.unlink()
            result["removed"].append(name)
            result["removed_size_bytes"] += size
        except FileNotFoundError:
            continue
        except OSError as exc:
            result["errors"].append({"file": name, "error": str(exc)})
    return result


def wait_for_hook_spool_guard_clear(
    source: Path, *, timeout_seconds: float
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_seconds
    status = read_hook_queue_status(source)
    while (
        status is not None
        and bool(status.get("spool_guard_active"))
        and time.monotonic() < deadline
    ):
        time.sleep(0.02)
        status = read_hook_queue_status(source)
    return status


def hook_queue_status_delta(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> dict[str, Any] | None:
    if before is None or after is None:
        return None
    delta: dict[str, Any] = {}
    # A newly allocated queue may have already exceeded the old counters.
    # Older writers have no creation timestamp on either sample.
    counter_reset = before.get("queue_started_at_unix") != after.get("queue_started_at_unix")
    for field in HOOK_QUEUE_COUNTERS:
        old, new = before.get(field), after.get(field)
        if type(old) is not int or type(new) is not int or old < 0 or new < 0:
            delta["incomplete_counters"] = True
            delta[field] = None
        elif new < old:
            counter_reset = True
            delta[field] = None
        else:
            delta[field] = new - old
    delta["counter_reset_detected"] = counter_reset
    delta["queue_depth_after"] = int(after.get("depth") or 0)
    delta["loss_observed"] = any(
        int(delta.get(field) or 0) > 0
        for field in (
            "dropped_full",
            "dropped_oversize",
            "dropped_unavailable",
            "dropped_window_budget",
            "dropped_window_closed",
            "dropped_spool_guard",
            "spool_guard_trips",
            "write_failures",
            "events_lost_on_write",
            "target_enqueue_timeouts",
        )
    )
    return delta


def hook_loss_counts_known(delta: dict[str, Any] | None) -> bool:
    return isinstance(delta, dict) and isinstance(delta.get("loss_observed"), bool) and not any(
        delta.get(flag)
        for flag in ("counter_reset_detected", "incomplete_counters", "drain_unconfirmed")
    )


def hook_transport_loss_summary(delta: dict[str, Any] | None) -> dict[str, Any]:
    """Expose transport failures without conflating them with foreign events."""

    if not isinstance(delta, dict) or not hook_loss_counts_known(delta):
        observed = isinstance(delta, dict) and delta.get("loss_observed") is True
        return {
            "status": "loss_observed" if observed else "unknown",
            "queue_drops": None,
            "oversized_plan_drops": None,
            "write_failures": None,
            "events_lost_on_write": None,
        }
    queue_drops = sum(
        int(delta.get(name) or 0)
        for name in (
            "dropped_full",
            "dropped_unavailable",
            "dropped_window_budget",
            "dropped_window_closed",
            "dropped_spool_guard",
            "target_enqueue_timeouts",
        )
    )
    return {
        "status": "loss_observed" if delta.get("loss_observed") else "no_loss_observed",
        "queue_drops": queue_drops,
        "oversized_plan_drops": int(delta.get("dropped_oversize") or 0),
        "write_failures": int(delta.get("write_failures") or 0),
        "events_lost_on_write": int(delta.get("events_lost_on_write") or 0),
        "target_enqueue_waits": int(delta.get("target_enqueue_waits") or 0),
        "target_enqueue_wait_ms": int(delta.get("target_enqueue_wait_ms") or 0),
        "target_enqueue_timeouts": int(delta.get("target_enqueue_timeouts") or 0),
        "window_budget_drops": int(delta.get("dropped_window_budget") or 0),
        "window_closed_drops": int(delta.get("dropped_window_closed") or 0),
        "spool_guard_drops": int(delta.get("dropped_spool_guard") or 0),
        "spool_guard_trips": int(delta.get("spool_guard_trips") or 0),
    }


class PostgresMetadataCollector(Collector):
    name = "postgres_metadata"

    def start(self, context: CollectorContext, options: dict[str, Any]) -> RunningCollector:
        reject_unknown(options, {"database"}, self.name)
        database = context.config.validate_database(str(options.get("database") or "postgres"))
        path = context.capture_dir / "postgres-metadata.json"
        command = [
            *context.config.postgres_command,
            "-X",
            "-qAt",
            "-d",
            database,
        ]
        script = (
            "\\set ON_ERROR_STOP on\n"
            f"{metadata_sql(context.config.node_role)}\n"
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'citus') "
            "AS _citracer_has_citus \\gset\n"
            "\\if :_citracer_has_citus\n"
            "\\set ON_ERROR_STOP off\n"
            f"{citus_topology_sql()}\n"
            "\\endif\n"
        )
        collector_env = {
            **os.environ,
            "PGAPPNAME": f"citracer_agent_metadata_{uuid.uuid4().hex[:8]}",
            "PGOPTIONS": "-c auto_explain.log_min_duration=-1 -c citracer.enabled=off",
        }
        completed = subprocess.run(
            command,
            input=script,
            text=True,
            capture_output=True,
            timeout=15.0,
            env=collector_env,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"postgres metadata query failed: {completed.stderr.strip()}")
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError("postgres metadata query returned invalid JSON")
        try:
            payload = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise RuntimeError("postgres metadata query returned invalid JSON") from exc
        has_citus = any(
            isinstance(extension, dict) and extension.get("name") == "citus"
            for extension in payload.get("extensions", [])
        )
        if has_citus:
            if len(lines) >= 2:
                try:
                    payload["citus_topology"] = json.loads(lines[1])
                except json.JSONDecodeError:
                    payload["citus_topology"] = {
                        "availability": "invalid",
                        "reason_code": "citus_topology_query_returned_invalid_json",
                    }
            elif completed.stderr.strip():
                payload["citus_topology"] = {
                    "availability": "missing",
                    "reason_code": "citus_topology_query_failed",
                    "detail": completed.stderr.strip()[:500],
                }
            else:
                topology_command = [
                    *context.config.postgres_command,
                    "-X",
                    "-qAt",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-d",
                    database,
                    "-c",
                    citus_topology_sql(),
                ]
                topology = subprocess.run(
                    topology_command,
                    text=True,
                    capture_output=True,
                    timeout=15.0,
                    env=collector_env,
                )
                if topology.returncode == 0:
                    try:
                        payload["citus_topology"] = json.loads(topology.stdout.strip())
                    except json.JSONDecodeError:
                        payload["citus_topology"] = {
                            "availability": "invalid",
                            "reason_code": "citus_topology_query_returned_invalid_json",
                        }
                else:
                    payload["citus_topology"] = {
                        "availability": "missing",
                        "reason_code": "citus_topology_query_failed",
                        "detail": topology.stderr.strip()[:500],
                    }
        else:
            payload["citus_topology"] = {
                "availability": "not_applicable",
                "reason_code": "citus_extension_not_installed",
            }
        write_json(path, payload)
        return CompletedCollector(
            self.name,
            [artifact_for(self.name, path, context.capture_dir, "application/json")],
        )


class CompletedCollector(RunningCollector):
    def __init__(self, name: str, artifacts: list[Artifact]) -> None:
        self.name = name
        self.artifacts = artifacts

    def stop(self) -> list[Artifact]:
        return self.artifacts


class RunningProcessCollector(RunningCollector):
    def __init__(
        self,
        name: str,
        process: subprocess.Popen[str],
        output_handle: Any,
        error_handle: Any,
        capture_dir: Path,
        outputs: list[tuple[Path, str]],
    ) -> None:
        self.name = name
        self.process = process
        self.output_handle = output_handle
        self.error_handle = error_handle
        self.capture_dir = capture_dir
        self.outputs = outputs
        self.stopped = False

    def stop(self) -> list[Artifact]:
        premature_exit = self.process.poll() is not None
        if not self.stopped:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3.0)
            self.output_handle.close()
            self.error_handle.close()
            self.stopped = True
        status_path = self.capture_dir / f"{self.name}-process-status.json"
        write_json(
            status_path,
            {
                "collector": self.name,
                "premature_exit": premature_exit,
                "return_code": self.process.returncode,
            },
        )
        artifacts = [
            artifact_for(self.name, path, self.capture_dir, media_type)
            for path, media_type in [
                *self.outputs,
                (status_path, "application/json"),
            ]
            if path.exists()
        ]
        if premature_exit:
            raise CollectorStopError(
                f"collector process exited before stop with code {self.process.returncode}",
                artifacts,
            )
        return artifacts


def collector_registry() -> dict[str, Collector]:
    collectors: list[Collector] = [
        ClockCollector(),
        PostgresActivityCollector(),
        PostgresAutoExplainCollector(),
        PostgresHookEventCollector(),
        PostgresLogCollector(),
        PostgresMetadataCollector(),
    ]
    return {collector.name: collector for collector in collectors}


def hook_event_document(event: dict[str, Any]) -> dict[str, Any]:
    plan, compatibility_adapter = decode_hook_event_plan(event)
    return {
        "schema_version": event.get("schema_version"),
        "source": event.get("source"),
        "pid": event.get("backend_pid"),
        "application_name": event.get("application_name"),
        "source_text_sha256": event.get("source_text_sha256"),
        "correlation_text_sha256": event.get("correlation_text_sha256"),
        "statement_kind": event.get("statement_kind"),
        "fdw_cursor_number": event.get("fdw_cursor_number"),
        "database_oid": event.get("database_oid"),
        "user_oid": event.get("user_oid"),
        "backend_started_at_unix": event.get("backend_started_at_unix"),
        "global_pid": event.get("global_pid"),
        "global_pid_source": event.get("global_pid_source"),
        "citus_backend_global_pid": event.get("citus_backend_global_pid"),
        "global_pid_consistent": event.get("global_pid_consistent"),
        "query_id": event.get("query_id"),
        "trace_id": event.get("trace_id"),
        "capture_mode": event.get("capture_mode"),
        "trace_propagation_status": event.get("trace_propagation_status"),
        "capture_window_id": event.get("capture_window_id"),
        "capture_window_generation": event.get("capture_window_generation"),
        "nesting_level": event.get("nesting_level"),
        "backend_statement_sequence": event.get("backend_statement_sequence"),
        "parent_backend_statement_sequence": event.get(
            "parent_backend_statement_sequence"
        ),
        "parent_link_status": event.get("parent_link_status"),
        # Independent opaque payload; legacy interval fields remain unchanged.
        "executor_timing": event.get("executor_timing"),
        "capture_source": "postgres_executor_hook",
        "capture_role": hook_event_role(event, plan),
        "duration_ms": event.get("duration_ms"),
        "started_at_unix": event.get("started_at_unix"),
        "completed_at_unix": event.get("finished_at_unix"),
        "timing_source": "postgres_executor_hook_interval",
        "instrumentation": event.get("instrumentation"),
        "settings_snapshot_id": event.get("settings_snapshot_id"),
        "effective_settings": event.get("effective_settings"),
        "result_observation": event.get("result_observation"),
        "network_observation": event.get("network_observation"),
        "plan_format": event.get("plan_format", "legacy_plan_object"),
        "compatibility_adapter": compatibility_adapter,
        "plan": plan,
    }


def hook_lifecycle_document(event: dict[str, Any]) -> dict[str, Any]:
    status = str(event.get("status") or "")
    if status not in {"started", "completed", "aborted"}:
        raise ValueError("PostgreSQL lifecycle event has an unsupported status")
    return {
        "schema_version": event.get("schema_version"),
        "source": event.get("source"),
        "pid": event.get("backend_pid"),
        "application_name": event.get("application_name"),
        "source_text_sha256": event.get("source_text_sha256"),
        "database_oid": event.get("database_oid"),
        "user_oid": event.get("user_oid"),
        "backend_started_at_unix": event.get("backend_started_at_unix"),
        "global_pid": event.get("global_pid"),
        "query_id": event.get("query_id"),
        "trace_id": event.get("trace_id"),
        "capture_mode": event.get("capture_mode"),
        "capture_window_id": event.get("capture_window_id"),
        "capture_window_generation": event.get("capture_window_generation"),
        "nesting_level": event.get("nesting_level"),
        "backend_statement_sequence": event.get("backend_statement_sequence"),
        "parent_backend_statement_sequence": event.get(
            "parent_backend_statement_sequence"
        ),
        "parent_link_status": event.get("parent_link_status"),
        "executor_timing": event.get("executor_timing"),
        "capture_source": "postgres_executor_lifecycle",
        "started_at_unix": event.get("started_at_unix"),
        "observed_at_unix": event.get("observed_at_unix"),
        "status": status,
        "reason": event.get("reason"),
    }


def decode_hook_event_plan(event: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    legacy_plan = event.get("plan")
    if isinstance(legacy_plan, dict):
        return legacy_plan, None

    if event.get("plan_format") != "postgres_explain_json":
        raise ValueError("PostgreSQL hook event has no supported plan payload")
    payload = event.get("plan_payload")
    if not isinstance(payload, str) or not payload.strip():
        raise ValueError("PostgreSQL hook event has an empty plan payload")

    try:
        return decode_explain_plan_payload(payload)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"PostgreSQL hook plan payload is not decodable: {exc}") from exc


def hook_event_role(event: dict[str, Any], plan: dict[str, Any] | None = None) -> str:
    if plan is None:
        plan, _ = decode_hook_event_plan(event)
    root = plan.get("Plan") if isinstance(plan, dict) else None
    if not isinstance(root, dict):
        return "statement"
    function_name = str(root.get("Function Name") or "")
    if function_name in {
        "fetch_intermediate_results",
        "worker_partition_query_result",
    }:
        return "citus_transfer"
    if function_name in {
        "worker_save_query_explain_analyze",
        "worker_last_saved_explain_analyze",
        "dump_local_wait_edges",
    }:
        return "citus_control"
    output = root.get("Output")
    if isinstance(output, list) and any(
        marker in str(item)
        for item in output
        for marker in (
            "assign_distributed_transaction_id(",
            "dump_local_wait_edges(",
        )
    ):
        return "citus_control"
    if int(event.get("nesting_level") or 0) > 0:
        return "task_plan"
    return "statement"


def hook_document_selected(
    document: dict[str, Any],
    mode: str,
    trace_tokens: tuple[str, ...],
    *,
    require_capture_membership: bool = False,
    require_exact_trace_identity: bool = False,
) -> bool:
    trace_id = str(document.get("trace_id") or "")
    capture_window_id = str(document.get("capture_window_id") or "")
    application_name = str(document.get("application_name") or "")
    exact_trace_match = any(
        trace_identity_matches(trace_id, token)
        or trace_identity_matches(application_name, token)
        for token in trace_tokens
    )
    if require_exact_trace_identity:
        return exact_trace_match and (
            mode != "worker" or isinstance(document.get("global_pid"), int)
        )
    if require_capture_membership:
        belongs_to_window = any(
            trace_identity_matches(trace_id, token)
            or capture_window_id == token
            or trace_identity_matches(application_name, token)
            for token in trace_tokens
        )
        if not belongs_to_window:
            return False
        if mode == "worker":
            return isinstance(document.get("global_pid"), int)
        return True
    if mode == "all":
        return True
    if mode == "worker":
        return isinstance(document.get("global_pid"), int)
    return exact_trace_match


def activity_sql(
    mode: str,
    trace_tokens: tuple[str, ...],
    *,
    include_query_text: bool = False,
) -> str:
    if mode == "worker":
        predicate = "a.application_name LIKE 'citus_internal gpid=%'"
        relation = "pg_stat_activity AS a"
        global_pid = (
            "NULLIF(substring(a.application_name from "
            "'^citus_internal gpid=([0-9]+)$'), '')::bigint"
        )
    elif mode == "regional":
        values = ", ".join(
            sql_literal(trace_application_name(token)) for token in trace_tokens
        )
        predicate = f"a.application_name = ANY (ARRAY[{values}])"
        relation = "pg_stat_activity AS a"
        global_pid = (
            "citus_calculate_gpid(citus_nodeid_for_gpid(citus_backend_gpid()), a.pid)"
        )
    else:
        values = ", ".join(sql_literal(f"{token}%") for token in trace_tokens)
        predicate = f"a.application_name LIKE ANY (ARRAY[{values}])"
        relation = "pg_stat_activity AS a"
        global_pid = "NULL::bigint"
    query_value = (
        "regexp_replace(a.query, E'[\\n\\r\\t]+', ' ', 'g')" if include_query_text else "NULL::text"
    )
    return f"""
SELECT jsonb_build_object(
  'sampled_at_unix', extract(epoch FROM clock_timestamp()),
  'activities', COALESCE(jsonb_agg(jsonb_build_object(
    'pid', a.pid,
    'global_pid', {global_pid},
    'application_name', a.application_name,
    'query_id', a.query_id,
    'user_name', a.usename,
    'state', a.state,
    'wait_event_type', a.wait_event_type,
    'wait_event', a.wait_event,
    'leader_pid', a.leader_pid,
    'backend_type', a.backend_type,
    'client_addr', host(a.client_addr),
    'client_port', a.client_port,
    'query_started_at_unix', extract(epoch FROM a.query_start),
    'xact_started_at_unix', extract(epoch FROM a.xact_start),
    'backend_started_at_unix', extract(epoch FROM a.backend_start),
    'blocking_pids', CASE
      WHEN a.wait_event_type = 'Lock' THEN to_jsonb(pg_blocking_pids(a.pid))
      ELSE '[]'::jsonb
    END,
    'query', {query_value}
  ) ORDER BY a.pid), '[]'::jsonb)
)::text
FROM {relation}
WHERE {predicate} AND a.state = 'active';
""".strip()


def metadata_sql(node_role: str = "coordinator") -> str:
    return f"""
SELECT jsonb_build_object(
  'sampled_at_unix', extract(epoch FROM clock_timestamp()),
  'server_version', current_setting('server_version'),
  'server_version_num', current_setting('server_version_num'),
  'system_identifier', (SELECT system_identifier::text FROM pg_control_system()),
  'database', current_database(),
  'extensions', COALESCE((
    SELECT jsonb_agg(jsonb_build_object(
      'name', extname,
      'version', extversion
    ) ORDER BY extname)
    FROM pg_extension
  ), '[]'::jsonb),
  'effective_settings', COALESCE((
    SELECT jsonb_agg(jsonb_build_object(
      'name', name,
      'setting', CASE
        WHEN lower(name) ~ '(password|passfile|passphrase|secret|token|credential|api[_-]?key|conninfo|sslkey|private[_-]?key)'
          THEN '[REDACTED]'
        ELSE setting
      END,
      'unit', unit,
      'source', source,
      'context', context,
      'pending_restart', pending_restart,
      'vartype', vartype
    ) ORDER BY name)
    FROM pg_settings
    WHERE TRUE
  ), '[]'::jsonb),
  'fdw_async_context', jsonb_build_object(
    'source', 'agent_pre_capture_database_context',
    'enable_async_append', current_setting('enable_async_append', true),
    'servers', COALESCE((
      SELECT jsonb_agg(jsonb_build_object(
        'server_name', srvname,
        'options', COALESCE(srvoptions, ARRAY[]::text[])
      ) ORDER BY srvname)
      FROM pg_foreign_server
    ), '[]'::jsonb),
    'foreign_tables', COALESCE((
      SELECT jsonb_agg(jsonb_build_object(
        'relation', c.oid::regclass::text,
        'server_name', s.srvname,
        'options', COALESCE(ft.ftoptions, ARRAY[]::text[])
      ) ORDER BY c.oid::regclass::text)
      FROM pg_foreign_table ft
      JOIN pg_foreign_server s ON s.oid = ft.ftserver
      JOIN pg_class c ON c.oid = ft.ftrelid
    ), '[]'::jsonb)
    ,
    'user_mappings', COALESCE((
      SELECT jsonb_agg(jsonb_build_object(
        'user_name', COALESCE(m.usename, 'PUBLIC'),
        'server_name', m.srvname,
        'options', COALESCE((
          SELECT jsonb_agg(
            CASE
              WHEN split_part(option_value, '=', 1) ~*
                '(password|secret|token|credential|api[_-]?key)'
                THEN split_part(option_value, '=', 1) || '=[REDACTED]'
              ELSE option_value
            END
            ORDER BY split_part(option_value, '=', 1)
          )
          FROM unnest(COALESCE(m.umoptions, ARRAY[]::text[])) AS option_value
        ), '[]'::jsonb)
      ) ORDER BY m.srvname, m.umuser)
      FROM pg_user_mappings m
    ), '[]'::jsonb)
  ),
  'settings', jsonb_build_object(
    'auto_explain.log_min_duration', current_setting('auto_explain.log_min_duration', true),
    'auto_explain.log_analyze', current_setting('auto_explain.log_analyze', true),
    'auto_explain.log_format', current_setting('auto_explain.log_format', true),
    'auto_explain.log_nested_statements',
      current_setting('auto_explain.log_nested_statements', true),
    'log_line_prefix', current_setting('log_line_prefix', true),
    'compute_query_id', current_setting('compute_query_id', true)
  )
)::text;
""".strip()


def citus_topology_sql() -> str:
    """Capture version-tolerant Citus placement metadata as catalog rows."""
    return """
SELECT jsonb_build_object(
  'availability', 'observed',
  'measurement_kind', 'observed',
  'attribution', 'execution_context',
  'sampled_at_unix', extract(epoch FROM clock_timestamp()),
  'nodes', COALESCE((
    SELECT jsonb_agg(to_jsonb(n) ORDER BY n.nodeid)
    FROM pg_dist_node n
  ), '[]'::jsonb),
  'local_groups', COALESCE((
    SELECT jsonb_agg(to_jsonb(g) ORDER BY g.groupid)
    FROM pg_dist_local_group g
  ), '[]'::jsonb),
  'partitions', COALESCE((
    SELECT jsonb_agg(to_jsonb(p) ORDER BY p.logicalrelid::text)
    FROM pg_dist_partition p
  ), '[]'::jsonb),
  'shards', COALESCE((
    SELECT jsonb_agg(to_jsonb(s) ORDER BY s.shardid)
    FROM pg_dist_shard s
  ), '[]'::jsonb),
  'placements', COALESCE((
    SELECT jsonb_agg(to_jsonb(p) ORDER BY p.shardid, p.groupid)
    FROM pg_dist_placement p
  ), '[]'::jsonb),
  'colocations', COALESCE((
    SELECT jsonb_agg(to_jsonb(c) ORDER BY c.colocationid)
    FROM pg_dist_colocation c
  ), '[]'::jsonb)
)::text;
""".strip()


def reject_unknown(options: dict[str, Any], allowed: set[str], collector: str) -> None:
    unknown = set(options) - allowed
    if unknown:
        raise ValueError(f"unknown options for {collector}: {sorted(unknown)}")


def artifact_for(collector: str, path: Path, root: Path, media_type: str) -> Artifact:
    payload = path.read_bytes()
    return Artifact(
        collector=collector,
        relative_path=path.relative_to(root).as_posix(),
        media_type=media_type,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, separators=(",", ":")) + "\n", encoding="utf-8")


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
