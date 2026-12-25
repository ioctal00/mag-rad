from __future__ import annotations

import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from citracer.agent.assemble import assemble_trace_bundle
from citracer.agent.cli import capture_id_for_node, prepare_requests
from citracer.agent.client import DistributedCaptureCoordinator, load_endpoints
from citracer.agent.hardware import build_hardware_context
from citracer.control.config import ControllerConfig
from citracer.control.examples import TraceExampleCatalog
from citracer.control.execution import PsqlQueryExecutor
from citracer.control.execution import normalize_result_semantics, normalize_session_settings
from citracer.control.sql_contract import one_sql_statement
from citracer.control.retention import StorageRetentionPolicy
from citracer.control.store import (
    RunStore,
    read_json_maybe_gz,
    write_json_atomic,
    write_json_gz_atomic,
)
from citracer.control.views import (
    FRONTEND_VIEW_NAMES,
    project_frontend_view,
    write_frontend_views,
)
from citracer.trace.document import build_trace_document
from citracer.comparison.trace_diff import build_trace_diff_result
from citracer.core.clock import build_clock_alignment
from citracer.core.model import canonical_json_cache
from citracer.core.sql import sql_hash

TERMINAL_STATUSES = {"complete", "failed", "aborted"}


class ControllerRuntime:
    def __init__(
        self,
        config: ControllerConfig,
        *,
        coordinator: DistributedCaptureCoordinator | None = None,
        query_executor: PsqlQueryExecutor | None = None,
    ) -> None:
        self.config = config
        self.store = RunStore(
            config.data_dir,
            retention_policy=StorageRetentionPolicy.from_config(config),
        )
        self.examples = TraceExampleCatalog(config.trace_catalog_file)
        self._coordinator_injected = coordinator is not None
        if coordinator is None and config.live_capture and config.nodes_file is not None:
            coordinator = DistributedCaptureCoordinator(load_endpoints(config.nodes_file))
        self.coordinator = coordinator
        self.query_executor = query_executor or PsqlQueryExecutor(
            max_result_bytes=config.max_result_bytes
        )
        self.pool = ThreadPoolExecutor(
            max_workers=config.max_concurrent_runs,
            thread_name_prefix="citracer-run",
        )
        self.condition = threading.Condition()
        self.submission_lock = threading.Lock()
        self.target_lock = threading.Lock()
        self.hardware_lock = threading.Lock()
        self.hardware_dir = config.data_dir / "contexts" / "hardware"
        self.hardware_dir.mkdir(parents=True, exist_ok=True)
        self.target_statuses: dict[str, dict[str, Any]] = {
            target.target_id: {"status": "checking"} for target in config.targets
        }
        self.closed = False
        if config.probe_targets_on_startup:
            threading.Thread(
                target=self.refresh_target_statuses,
                name="citracer-target-probe",
                daemon=True,
            ).start()

    def require_live_capture(self) -> None:
        if not self.config.live_capture or self.coordinator is None:
            raise ValueError(
                "this controller only serves saved traces; live capture is not configured"
            )

    def submit(self, value: Any) -> dict[str, Any]:
        self.require_live_capture()
        request = self.parse_run_request(value)
        with self.submission_lock:
            self._require_queue_slot()
            state = self.store.create(request)
            self.pool.submit(self._execute_run, state["run_id"], request)
        return state

    def _require_queue_slot(self) -> None:
        active = sum(
            state.get("status") in {"queued", "running"}
            for state in self.store.list(limit=self.config.max_queued_runs + 1)
        )
        if active >= self.config.max_queued_runs:
            raise ValueError("the Citracer run queue is full")

    def resume_collection(self, run_id: str) -> dict[str, Any]:
        """Finish a terminal run from its durable SQL result, without opening a SQL session."""
        self.require_live_capture()
        with self.submission_lock:
            state = self.store.get(run_id)
            if state["status"] not in TERMINAL_STATUSES or state.get("evidence_status") == "complete":
                return state
            self._require_queue_slot()
            directory = self.store.path(run_id)
            execution = read_json_maybe_gz(directory / "execution/execution.json")
            if execution.get("status") != "complete" or not execution.get("result_sha256"):
                raise ValueError("no successful SQL result is available for collection")
            request = read_json_maybe_gz(directory / "request.json")
            captures = read_json_maybe_gz(directory / "capture/state.json")["captures"]
            if not captures or any(capture_id_for_node(run_id, n) != v for n, v in captures.items()):
                raise ValueError("saved node captures belong to a different run")
            anchor = directory / "capture/clock-alignment.json"
            alignment = read_json_maybe_gz(anchor) if anchor.is_file() else {}
            state = self._transition(
                run_id, status="queued", phase="resuming_collection", progress=0.62,
                finished_at_unix=None,
            )
            self.pool.submit(self._resume_collection, run_id, request, captures, alignment, execution)
            return state

    def _resume_collection(
        self, run_id: str, request: dict, captures: dict, alignment: dict, execution: dict
    ) -> None:
        try:
            self._transition(run_id, status="running", phase="collecting_nodes")
            directory = self.store.path(run_id) / "capture/nodes"
            manifest = self.coordinator.stop_and_collect(
                captures, directory, delete_remote=True, retain_archives=False
            )
            manifest["clock_alignment"] = alignment
            write_json_atomic(directory / "distributed-capture.json", manifest)
            self._finish_trace(run_id, request, execution, [], recovered=True)
        except Exception as exc:
            self._transition(
                run_id, status="failed", phase="collection_failed", progress=1.0,
                finished_at_unix=time.time(), execution=execution, error=str(exc),
            )

    def status(self, run_id: str) -> dict[str, Any]:
        return self.store.get(run_id)

    def list_runs(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list(limit=max(1, min(500, limit)))

    def delete_run(self, run_id: str) -> dict[str, Any]:
        return self.store.delete(run_id)

    def list_examples(self) -> list[dict[str, Any]]:
        return self.examples.list()

    def list_query_templates(self) -> list[dict[str, Any]]:
        return self.examples.list_templates()

    def database_schema(self, target_id: str) -> dict[str, Any]:
        target = self.config.target(target_id)
        catalog = getattr(self.query_executor, "schema_catalog", None)
        if not callable(catalog):
            raise ValueError("database schema discovery is unsupported")
        return catalog(
            target,
            timeout_seconds=max(3.0, self.config.target_probe_timeout_seconds),
        )

    def hardware_inventory(self) -> dict[str, Any]:
        current = self.hardware_dir / "current.json"
        if not current.is_file():
            return {
                "schema_version": "citracer-hardware-context-v1",
                "availability": "unavailable",
                "reason_code": "manual_hardware_refresh_not_run",
                "nodes": {},
                "failures": {},
                "refresh_policy": "manual_or_cluster_membership_change",
            }
        value = json.loads(current.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("stored hardware inventory is not a JSON object")
        return value

    def refresh_hardware_inventory(self) -> dict[str, Any]:
        self.require_live_capture()
        with self.submission_lock, self.hardware_lock:
            active = any(
                state.get("status") in {"queued", "running"}
                for state in self.store.list(limit=self.config.max_queued_runs + 1)
            )
            if active:
                raise ValueError("hardware inventory cannot refresh while a query run is active")
            coordinator = self.coordinator
            if not self._coordinator_injected:
                coordinator = DistributedCaptureCoordinator(
                    load_endpoints(self.config.nodes_file)
                )
            context = build_hardware_context(coordinator.hardware_inventory())
            hardware = context["hardware"]
            if hardware.get("availability") == "unavailable":
                raise ValueError(
                    "hardware inventory refresh failed on every configured node"
                )
            suffix = str(hardware["inventory_id"]).rsplit(":", 1)[-1]
            write_json_atomic(self.hardware_dir / f"{suffix}.json", hardware)
            write_json_atomic(self.hardware_dir / "current.json", hardware)
            self.coordinator = coordinator
            return hardware

    def example_trace(self, example_id: str) -> dict[str, Any]:
        return self.examples.get(example_id).trace()

    def wait(self, run_id: str, *, after_revision: int, timeout_seconds: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, min(30.0, timeout_seconds))
        with self.condition:
            while True:
                state = self.store.get(run_id)
                if (
                    int(state.get("revision") or 0) > after_revision
                    or state.get("status") in TERMINAL_STATUSES
                ):
                    return state
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return state
                self.condition.wait(remaining)

    def artifact_index(self, run_id: str) -> list[dict[str, Any]]:
        return self.store.artifact_index(run_id)

    def artifact(self, run_id: str, relative: str) -> Path:
        return self.store.artifact_path(run_id, relative)

    def compare_runs(self, value: Any) -> dict[str, Any]:
        request = self.parse_comparison_request(value)
        source_kind = str(request.pop("source_kind"))
        before_ref = str(request.pop("before_source_id"))
        after_ref = str(request.pop("after_source_id"))
        if source_kind == "run":
            before = self._completed_trace(before_ref)
            after = self._completed_trace(after_ref)
        else:
            before = self.example_trace(before_ref)
            after = self.example_trace(after_ref)
        before_signature = result_signature(before)
        after_signature = result_signature(after)
        rule = "semantic_result_sha256_v1"
        if before_signature is None or after_signature is None:
            legacy_before = legacy_result_signature(before)
            legacy_after = legacy_result_signature(after)
            if legacy_before is not None and legacy_after is not None:
                # Archived traces hash the raw psql CSV output. Equal hashes prove a
                # byte-identical result; different bytes may still be a reordering.
                rule = "legacy_raw_output_sha256_v0"
                before_signature, after_signature = legacy_before, legacy_after
                if legacy_before == legacy_after:
                    result_status = "equivalent"
                    comparison_status = "comparable"
                else:
                    result_status = "indeterminate"
                    comparison_status = "legacy_raw_output_differs"
            else:
                result_status = "indeterminate"
                comparison_status = "result_signature_missing"
        elif not compatible_result_signatures(before_signature, after_signature):
            result_status = "indeterminate"
            comparison_status = "result_semantics_changed"
        elif before_signature["result_sha256"] == after_signature["result_sha256"]:
            result_status = "equivalent"
            comparison_status = "comparable"
        else:
            result_status = "not_equivalent"
            comparison_status = "comparable"
        request["result_contract"] = {
            "status": result_status,
            "rule": rule,
            "comparison_status": comparison_status,
            "before_signature": before_signature,
            "after_signature": after_signature,
            "evidence_ref": [
                f"{source_kind}:{before_ref}:execution_state.result_evidence",
                f"{source_kind}:{after_ref}:execution_state.result_evidence",
            ],
            "note": (
                "Archived traces record only a SHA-256 of the raw psql CSV output. Equal "
                "hashes prove byte-identical results; unequal hashes are left indeterminate "
                "because row order was not canonicalized."
                if rule == "legacy_raw_output_sha256_v0"
                else "The controller compares canonical result values under the recorded "
                "ordered, unordered-multiset, scalar, or row-count-only semantics."
            ),
        }
        record = build_trace_diff_result(before, after, request)
        record["controller_comparison"] = {
            "source_kind": source_kind,
            "before_source_id": before_ref,
            "after_source_id": after_ref,
            "result_status_derived_by_controller": True,
        }
        if source_kind == "run":
            record["controller_comparison"].update(
                {"before_run_id": before_ref, "after_run_id": after_ref}
            )
            comparison_dir = self.store.path(after_ref) / "comparisons"
            comparison_dir.mkdir(parents=True, exist_ok=True)
            suffix = str(record["diff_id"]).rsplit(":", 1)[-1]
            relative = f"comparisons/{suffix}.json.gz"
            record["controller_comparison"]["artifact_ref"] = (
                f"run:{after_ref}:{relative}"
            )
            write_json_gz_atomic(self.store.path(after_ref) / relative, record)
        else:
            record["controller_comparison"].update(
                {"before_example_id": before_ref, "after_example_id": after_ref}
            )
        return record

    def view(self, run_id: str, name: str) -> dict[str, Any]:
        if name not in FRONTEND_VIEW_NAMES:
            raise KeyError(f"unknown frontend view: {name}")
        run_dir = self.store.path(run_id)
        view_path = run_dir / "views" / f"{name}.json"
        if view_path.is_file() or view_path.with_name(f"{view_path.name}.gz").is_file():
            value = read_json_maybe_gz(view_path)
            if not isinstance(value, dict):
                raise ValueError(f"invalid frontend view: {name}")
            return value
        trace = self._completed_trace(run_id)
        execution = self._run_execution(run_id)
        return project_frontend_view(name, trace, execution)

    def rebuild_views(self, run_id: str) -> dict[str, str]:
        """Recreate the materialized summary view from the stored trace document."""
        run_dir = self.store.path(run_id)
        trace = read_json_maybe_gz(run_dir / "trace" / "trace-document.json.gz")
        if not isinstance(trace, dict):
            raise ValueError(f"run {run_id} has an invalid trace document")
        execution = self._run_execution(run_id)
        return write_frontend_views(run_dir, trace, execution)

    def system(
        self,
        *,
        include_node_health: bool = False,
        refresh_targets: bool = False,
    ) -> dict[str, Any]:
        if refresh_targets:
            self.refresh_target_statuses()
        with self.target_lock:
            target_statuses = dict(self.target_statuses)
        hardware_context = self.hardware_inventory()
        result = {
            "schema_version": "citracer-controller-system-v1",
            "server_id": self.config.server_id,
            "live_capture": self.config.live_capture,
            "public_base_url": self.config.public_base_url or None,
            "data_root": str(self.config.data_dir),
            "run_layout": "runs/YYYYMMDDTHHMMSS.ffffffZ--label",
            "transport": {
                "postgres_to_node_agent": "bounded_shared_queue_to_local_atomic_spool",
                "node_agent_to_controller": "authenticated_HTTP_archive_pull",
                "postgres_backend_opens_network_socket": False,
            },
            "hook_activation": {
                "gac": "session_trace",
                "regional_coordinator": "propagated_fdw_application_marker_then_exact_remote_sql_correlation",
                "worker": "exact_set_local_trace_identity_propagated_by_citus",
                "compatibility_fallback": "bounded_window_citus_internal_then_global_pid_and_task_hash_correlation",
                "failsafe": "target enqueue is bounded and all loss remains fail-closed",
                "structured_hook_required": self.config.require_hook_capture,
                "activity_sampling": self.config.activity_sampling,
            },
            "trace_root_contract": "exactly_one_gac_statement_at_nesting_level_zero",
            "targets": [
                {
                    "target_id": target.target_id,
                    "node_id": target.node_id,
                    "database": target.database,
                    "label": target.label,
                    "node_role": target.node_role,
                    "logical_region": target.logical_region,
                    "description": target.description,
                    "default": target.default,
                    "distributed_trace_supported": target.distributed_trace_supported,
                    "read_only": target.read_only,
                    "max_query_seconds": target.max_query_seconds,
                    "connection": target_statuses.get(target.target_id, {"status": "unknown"}),
                }
                for target in self.config.targets
            ],
            "trace_examples": {
                "count": len(self.examples),
                "catalog_configured": self.config.trace_catalog_file is not None,
                "list_url": "/v1/examples",
            },
            "hardware_context": {
                "availability": hardware_context.get("availability"),
                "inventory_id": hardware_context.get("inventory_id"),
                "refresh_policy": "manual_or_cluster_membership_change",
            },
            "api": {
                "submit": "/v1/runs",
                "poll": "/v1/runs/{run_id}/wait?after_revision=N&timeout_seconds=20",
                "views": (
                    "/v1/runs/{run_id}/views/"
                    "{summary|trace-document|diagnosis|operator-graph|placement-graph|"
                    "timeline|plan-templates|distributed-stages|intermediate-results|"
                    "canonical-snapshot|"
                    "evidence-ledger|diagnostic-metrics|metrics}"
                ),
                "artifacts": "/v1/runs/{run_id}/artifacts",
                "compare": "/v1/comparisons",
                "examples": "/v1/examples",
                "query_templates": "/v1/query-templates",
                "database_schema": "/v1/targets/{target_id}/schema",
                "hardware": "/v1/hardware",
                "refresh_hardware": "/v1/hardware/refresh",
            },
        }
        if include_node_health and self.coordinator is not None:
            health_report = getattr(self.coordinator, "health_report", None)
            result["nodes"] = (
                health_report() if callable(health_report) else self.coordinator.health()
            )
        return result

    def refresh_target_statuses(self) -> dict[str, dict[str, Any]]:
        probe = getattr(self.query_executor, "probe", None)
        statuses: dict[str, dict[str, Any]] = {}
        for target in self.config.targets:
            if callable(probe):
                statuses[target.target_id] = probe(
                    target,
                    timeout_seconds=self.config.target_probe_timeout_seconds,
                )
            else:
                statuses[target.target_id] = {"status": "unknown"}
        with self.target_lock:
            self.target_statuses = statuses
        return statuses

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok" if not self.closed else "stopping",
            "server_id": self.config.server_id,
            "sampled_at_unix": time.time(),
            "run_count": len(self.store.list(limit=500)),
            "auth_required": self.config.auth_required,
            "trace_example_count": len(self.examples),
        }

    def close(self) -> None:
        self.closed = True
        self.pool.shutdown(wait=True, cancel_futures=False)

    def parse_run_request(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("run request must be an object")
        allowed = {
            "target_id",
            "sql",
            "label",
            "logical_question_id",
            "query_variant_id",
            "dataset_snapshot_id",
            "session_settings",
            "result_semantics",
            "timeout_seconds",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown run request fields: {sorted(unknown)}")
        target_id = str(value.get("target_id") or "")
        target = self.config.target(target_id)
        sql = str(value.get("sql") or "").strip()
        if not sql:
            raise ValueError("sql must not be empty")
        if "\x00" in sql:
            raise ValueError("sql must not contain a NUL byte")
        if re.search(r"(?m)^\s*\\", sql):
            raise ValueError("psql meta-commands are not accepted by the SQL API")
        if len(sql.encode()) > self.config.max_sql_bytes:
            raise ValueError("sql exceeds the configured request limit")
        sql = one_sql_statement(sql)
        timeout = float(value.get("timeout_seconds", target.max_query_seconds))
        if not 1.0 <= timeout <= target.max_query_seconds:
            raise ValueError(f"timeout_seconds must be between 1 and {target.max_query_seconds:g}")
        request = {
            "schema_version": "citracer-run-request-v1",
            "target_id": target_id,
            "sql": sql,
            "label": str(value.get("label") or "query")[:128],
            "timeout_seconds": timeout,
            "query_identity": {"normalized_sql_hash": sql_hash(sql)},
        }
        if value.get("logical_question_id"):
            request["query_identity"]["logical_question_id"] = str(value["logical_question_id"])
        if value.get("query_variant_id"):
            request["query_identity"]["query_variant_id"] = str(value["query_variant_id"])
        if value.get("dataset_snapshot_id"):
            dataset_snapshot_id = str(value["dataset_snapshot_id"]).strip()
            if len(dataset_snapshot_id) > 256:
                raise ValueError("dataset_snapshot_id exceeds 256 characters")
            request["dataset_snapshot_id"] = dataset_snapshot_id
        session_settings = normalize_session_settings(value.get("session_settings"))
        if session_settings:
            request["session_settings"] = session_settings
        result_semantics = normalize_result_semantics(value.get("result_semantics"))
        if result_semantics:
            request["result_semantics"] = result_semantics
        return request

    def parse_comparison_request(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("comparison request must be an object")
        allowed = {
            "before_run_id",
            "after_run_id",
            "before_example_id",
            "after_example_id",
            "logical_question_id",
            "transition_id",
            "declared_at",
            "label",
            "description",
            "declared_action",
            "external_refs",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown comparison request fields: {sorted(unknown)}")
        before_run_id = str(value.get("before_run_id") or "")
        after_run_id = str(value.get("after_run_id") or "")
        before_example_id = str(value.get("before_example_id") or "")
        after_example_id = str(value.get("after_example_id") or "")
        run_pair = bool(before_run_id or after_run_id)
        example_pair = bool(before_example_id or after_example_id)
        if run_pair == example_pair:
            raise ValueError(
                "provide exactly one before/after pair of run IDs or example IDs"
            )
        if run_pair:
            source_kind = "run"
            before_source_id, after_source_id = before_run_id, after_run_id
        else:
            source_kind = "example"
            before_source_id, after_source_id = before_example_id, after_example_id
        if not before_source_id or not after_source_id:
            raise ValueError(f"before_{source_kind}_id and after_{source_kind}_id are required")
        if before_source_id == after_source_id:
            raise ValueError("before and after sources must differ")
        declared_action = value.get("declared_action")
        if declared_action is not None and not isinstance(declared_action, dict):
            raise ValueError("declared_action must be an object or null")
        logical_question_id = str(value.get("logical_question_id") or "")
        if not logical_question_id:
            if source_kind == "run":
                logical_question_id = self._shared_query_identity(
                    before_source_id, after_source_id
                )
            else:
                before_example = self.examples.get(before_source_id)
                after_example = self.examples.get(after_source_id)
                if before_example.pair_id and before_example.pair_id == after_example.pair_id:
                    logical_question_id = before_example.pair_id
                else:
                    raise ValueError(
                        "logical_question_id is required for examples outside one pair"
                    )
        before_identity = (
            self._run_query_identity(before_source_id)
            if source_kind == "run"
            else trace_query_identity(self.example_trace(before_source_id))
        )
        after_identity = (
            self._run_query_identity(after_source_id)
            if source_kind == "run"
            else trace_query_identity(self.example_trace(after_source_id))
        )
        result = dict(value)
        for name in (
            "before_run_id",
            "after_run_id",
            "before_example_id",
            "after_example_id",
        ):
            result.pop(name, None)
        result.update(
            {
                "source_kind": source_kind,
                "before_source_id": before_source_id,
                "after_source_id": after_source_id,
                "before_trace_ids": [before_source_id],
                "after_trace_ids": [after_source_id],
                "logical_question_id": logical_question_id,
                "before_query_identity": before_identity,
                "after_query_identity": after_identity,
            }
        )
        return result

    def _completed_trace(self, run_id: str) -> dict[str, Any]:
        state = self.store.get(run_id)
        if state.get("status") != "complete":
            raise ValueError(f"run {run_id} is not complete")
        path = self.store.artifact_path(run_id, "trace/trace-document.json")
        value = read_json_maybe_gz(path)
        if not isinstance(value, dict):
            raise ValueError(f"run {run_id} has an invalid trace document")
        return value

    def _run_execution(self, run_id: str) -> dict[str, Any]:
        run_dir = self.store.path(run_id)
        try:
            value = read_json_maybe_gz(run_dir / "execution" / "execution.json")
        except FileNotFoundError:
            state = self.store.get(run_id)
            value = state.get("execution")
            if value is None:
                return {}
        if not isinstance(value, dict):
            raise ValueError(f"run {run_id} has invalid execution metadata")
        return value

    def _run_query_identity(self, run_id: str) -> dict[str, Any]:
        request = json.loads((self.store.path(run_id) / "request.json").read_text(encoding="utf-8"))
        identity = request.get("query_identity") if isinstance(request, dict) else None
        return dict(identity) if isinstance(identity, dict) else {}

    def _shared_query_identity(self, before_run_id: str, after_run_id: str) -> str:
        before = self._run_query_identity(before_run_id)
        after = self._run_query_identity(after_run_id)
        before_logical = str(before.get("logical_question_id") or "")
        after_logical = str(after.get("logical_question_id") or "")
        if before_logical and before_logical == after_logical:
            return before_logical
        before_sql = str(before.get("normalized_sql_hash") or "")
        after_sql = str(after.get("normalized_sql_hash") or "")
        if before_sql and before_sql == after_sql:
            return f"same-sql:{before_sql}"
        raise ValueError(
            "logical_question_id is required when the runs do not share the same "
            "declared logical question or normalized SQL identity"
        )

    def _execute_run(self, run_id: str, request: dict[str, Any]) -> None:
        run_dir = self.store.path(run_id)
        capture_ids: dict[str, str] | None = None
        clock_start_probes: dict[str, Any] = {}
        clock_alignment: dict[str, Any] = {}
        execution: dict[str, Any] | None = None
        warnings: list[str] = []
        try:
            self._transition(
                run_id,
                status="running",
                phase="preparing_capture",
                progress=0.08,
                started_at_unix=time.time(),
            )
            health = self.coordinator.health()
            write_json_atomic(run_dir / "capture/node-health.json", health)
            target = self.config.target(request["target_id"])
            target_health = health.get(target.node_id)
            if not isinstance(target_health, dict):
                raise RuntimeError(
                    f"query target node is absent from node-agent health: {target.node_id}"
                )
            target_node = target_health.get("node")
            target_role = (
                str(target_node.get("node_role") or "") if isinstance(target_node, dict) else ""
            )
            if target_role not in {"gac", "analytics", "analytics_client"}:
                raise RuntimeError(
                    "the current global trace contract requires a GAC query target; "
                    f"{target.node_id} advertises role {target_role!r}"
                )
            if self.config.require_hook_capture:
                unavailable = sorted(
                    node_id
                    for node_id, status in health.items()
                    if not hook_capture_available(status)
                )
                if unavailable:
                    raise RuntimeError(
                        "structured PostgreSQL hook capture is unavailable on: "
                        + ", ".join(unavailable)
                    )
            capture_ttl = max(
                self.config.default_ttl_seconds,
                float(request["timeout_seconds"]) + 60.0,
            )
            insufficient_ttl_nodes = sorted(
                node_id
                for node_id, status in health.items()
                if isinstance(status, dict)
                and isinstance(status.get("limits"), dict)
                and float(status["limits"].get("max_capture_seconds") or 0.0) < capture_ttl
            )
            if insufficient_ttl_nodes:
                raise RuntimeError(
                    f"capture TTL {capture_ttl:g}s exceeds the advertised node limit on: "
                    + ", ".join(insufficient_ttl_nodes)
                )
            requests = prepare_requests(
                health,
                trace_token=run_id,
                gac_database=target.database,
                regional_database=self.config.regional_database,
                interval_seconds=0.05,
                ttl_seconds=capture_ttl,
                activity_sampling=self.config.activity_sampling,
                auto_explain_crosscheck=self.config.auto_explain_crosscheck,
                capture_prefix=run_id,
            )
            write_json_atomic(run_dir / "capture/requests.json", requests)
            clock_start_probes = self.coordinator.calibrate_clocks()
            started = self.coordinator.start(requests)
            capture_ids = {node: str(response["capture_id"]) for node, response in started.items()}
            write_json_atomic(
                run_dir / "capture/state.json",
                {
                    "captures": capture_ids,
                    "clock_start_probes": clock_start_probes,
                },
            )

            self._transition(
                run_id,
                phase="executing_sql",
                progress=0.3,
                execution_started_at_unix=time.time(),
            )
            execution = self.query_executor.execute(
                target,
                request["sql"],
                run_id,
                run_dir,
                timeout_seconds=float(request["timeout_seconds"]),
                session_settings=request.get("session_settings"),
                result_semantics=request.get("result_semantics"),
            )

            self._transition(run_id, phase="collecting_nodes", progress=0.62)
            clock_finish_probes = self.coordinator.calibrate_clocks(
                tolerate_failures=True
            )
            clock_alignment = build_clock_alignment(
                clock_start_probes,
                clock_finish_probes,
            )
            write_json_atomic(
                run_dir / "capture/clock-alignment.json",
                clock_alignment,
            )
            manifest = self.coordinator.stop_and_collect(
                capture_ids,
                run_dir / "capture" / "nodes",
                delete_remote=True,
                retain_archives=False,
            )
            if any(item.get("stage") in {"archive", "stop", "verify"}
                   for item in manifest.get("failures", {}).values()):
                # Verified nodes are durable locally. A transport retry addresses
                # only the missing captures, using the same SQL execution ID.
                manifest = self.coordinator.stop_and_collect(
                    capture_ids, run_dir / "capture" / "nodes",
                    delete_remote=True, retain_archives=False,
                )
            capture_ids = None
            manifest["clock_alignment"] = clock_alignment
            write_json_atomic(run_dir / "capture" / "nodes" / "distributed-capture.json", manifest)

            if execution["status"] != "complete":
                raise RuntimeError(f"SQL execution ended with status {execution['status']}")

            self._finish_trace(run_id, request, execution, warnings)
        except Exception as exc:
            if capture_ids is not None:
                try:
                    if not clock_alignment:
                        clock_finish_probes = self.coordinator.calibrate_clocks(
                            tolerate_failures=True
                        )
                        clock_alignment = build_clock_alignment(
                            clock_start_probes,
                            clock_finish_probes,
                        )
                    collection = run_dir / "capture" / "nodes"
                    recovery_dir = collection if collection.is_dir() else run_dir / "capture" / "recovery"
                    recovery = self.coordinator.stop_and_collect(
                        capture_ids,
                        recovery_dir,
                        delete_remote=True,
                        retain_archives=False,
                    )
                    recovery["clock_alignment"] = clock_alignment
                    write_json_atomic(
                        recovery_dir / "distributed-capture.json",
                        recovery,
                    )
                except Exception as cleanup_exc:
                    warnings.append(f"capture cleanup failed: {cleanup_exc}")
            self._transition(
                run_id,
                status="failed",
                phase="failed",
                progress=1.0,
                finished_at_unix=time.time(),
                execution=execution,
                error=str(exc),
                warnings=warnings,
            )
            if self.store.retention_policy.is_enabled:
                self.store.enforce_retention(protect_run_ids={run_id})

    def _finish_trace(
        self, run_id: str, request: dict, execution: dict, warnings: list[str],
        *, recovered: bool = False,
    ) -> None:
        run_dir = self.store.path(run_id)
        self._transition(run_id, phase="assembling_trace", progress=0.78)
        execution_context = {
            "query_identity": request["query_identity"],
            "declared_session_settings": request.get("session_settings", {}),
            "outcomes": {
                "duration_ms": execution["duration_ms"],
                "status": execution["status"],
            },
            "result_evidence": {
                key: execution.get(key)
                for key in (
                    "result_sha256",
                    "result_size_bytes",
                    "result_line_count",
                    "result_row_count",
                    "result_semantics",
                    "result_semantics_source",
                    "canonicalization_version",
                    "column_type_signature",
                    "column_type_signature_status",
                    "column_types",
                    "null_encoding",
                    "hash_algorithm",
                    "verification_strength",
                )
            },
        }
        execution_path = run_dir / "execution" / "execution.json"
        if not execution_path.is_file():
            write_json_atomic(execution_path, execution)
        if recovered:
            try:
                previous_bundle = read_json_maybe_gz(
                    run_dir / "source" / "collector-bundle.json.gz"
                )
            except FileNotFoundError:
                previous_bundle = {}
            if isinstance(previous_bundle, dict):
                original = previous_bundle.get("execution_context", {})
                if isinstance(original, dict) and "hardware" in original:
                    execution_context["hardware"] = original["hardware"]
        else:
            hardware = self.hardware_inventory()
            if hardware.get("availability") in {"observed", "partial"}:
                execution_context["hardware"] = hardware
        if request.get("dataset_snapshot_id"):
            execution_context["dataset"] = {
                "snapshot_id": request["dataset_snapshot_id"]
            }
        bundle = assemble_trace_bundle(
            run_dir / "capture" / "nodes",
            trace_token=run_id,
            capture_membership_token=run_id,
            execution_context=execution_context,
        )
        collector_bundle_path = run_dir / "source" / "collector-bundle.json.gz"
        write_json_gz_atomic(collector_bundle_path, bundle)
        (run_dir / "source" / "collector-bundle.json").unlink(missing_ok=True)
        with canonical_json_cache():
            trace = build_trace_document(
                bundle,
                source_bundle_ref="source/collector-bundle.json",
            )
            trace_document_path = run_dir / "trace" / "trace-document.json.gz"
            write_json_gz_atomic(
                trace_document_path,
                trace,
                cache_children=True,
            )
            (run_dir / "trace" / "trace-document.json").unlink(missing_ok=True)
            evidence_status = trace_evidence_status(trace)
            if evidence_status != "complete":
                coverage = trace["operator_execution_graph"]["coverage"]["actual_worker_plans"]
                warning = (
                    "trace was retained with incomplete or lossy evidence; inspect validation "
                    "and capture diagnostics"
                )
                if hidden := coverage.get("unresolved_repartition_tasks"):
                    warning += (
                        f". {hidden} repartition tasks hidden by Citus EXPLAIN were not "
                        "resolved from their partition result IDs. Stage observations "
                        "are available separately."
                    )
                warnings.append(warning)

            self._transition(run_id, phase="building_views", progress=0.92)
            view_paths = write_frontend_views(run_dir, trace, execution)
        if (
            evidence_status == "complete"
            and collector_bundle_path.is_file()
            and collector_bundle_path.stat().st_size > 0
            and trace_document_path.is_file()
            and trace_document_path.stat().st_size > 0
        ):
            _prune_raw_node_captures(run_dir / "capture" / "nodes")
        write_json_atomic(
            run_dir / "artifact-index.json",
            {
                "schema_version": "citracer-run-artifacts-v1",
                "run_id": run_id,
                "entry_points": {
                    "request": "request.json",
                    "sql": "query.sql",
                    "execution": "execution/execution.json",
                    "distributed_capture": ("capture/nodes/distributed-capture.json"),
                    "collector_bundle": "source/collector-bundle.json.gz",
                    "trace_document": "trace/trace-document.json.gz",
                },
                "views": view_paths,
                "dynamic_artifact_index": f"/v1/runs/{run_id}/artifacts",
            },
        )
        self._transition(
            run_id,
            status="complete",
            phase="complete",
            progress=1.0,
            finished_at_unix=time.time(),
            execution=execution,
            trace_document_id=trace["document_id"],
            evidence_status=evidence_status,
            warnings=warnings,
            error=None,
        )
        if self.store.retention_policy.is_enabled:
            self.store.enforce_retention(protect_run_ids={run_id})

    def _transition(self, run_id: str, **changes: Any) -> dict[str, Any]:
        state = self.store.update(run_id, **changes)
        with self.condition:
            self.condition.notify_all()
        return state


def _prune_raw_node_captures(nodes_dir: Path) -> None:
    if not nodes_dir.is_dir():
        return
    for entry in list(nodes_dir.iterdir()):
        if entry.name == "distributed-capture.json":
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        elif entry.name.endswith(".tar.gz") or entry.name in {
            ".collection.json",
            ".collection.lock",
        }:
            entry.unlink(missing_ok=True)


def hook_capture_available(status: Any) -> bool:
    if not isinstance(status, dict):
        return False
    hook = status.get("hook_capture")
    if isinstance(hook, dict):
        return bool(hook.get("available"))
    enabled = status.get("enabled_collectors")
    return isinstance(enabled, list) and "postgres_hook_events" in enabled


def trace_evidence_status(trace: dict[str, Any]) -> str:
    validation = trace.get("validation")
    if not isinstance(validation, dict) or not validation.get("complete"):
        return "partial"
    instrumentation = trace.get("capture_context", {}).get("instrumentation", {})
    quality = instrumentation.get("capture_quality") if isinstance(instrumentation, dict) else None
    if isinstance(quality, dict) and quality.get("status") != "complete":
        return "partial"
    return "complete"


def trace_query_identity(trace: Mapping[str, Any]) -> dict[str, Any]:
    state = trace.get("execution_state")
    if isinstance(state, Mapping) and isinstance(state.get("query_identity"), Mapping):
        return dict(state["query_identity"])
    snapshot = trace.get("canonical_snapshot")
    if isinstance(snapshot, Mapping):
        identity = snapshot.get("identity")
        if isinstance(identity, Mapping) and isinstance(identity.get("query"), Mapping):
            return dict(identity["query"])
    return {}


def result_signature(trace: dict[str, Any]) -> dict[str, Any] | None:
    evidence = trace.get("execution_state", {}).get("result_evidence", {})
    required = (
        "result_sha256",
        "result_semantics",
        "canonicalization_version",
        "column_type_signature_status",
        "null_encoding",
        "hash_algorithm",
    )
    if not isinstance(evidence, dict) or any(evidence.get(key) is None for key in required):
        return None
    return {
        key: evidence.get(key)
        for key in (
            "result_sha256",
            "result_semantics",
            "canonicalization_version",
            "column_type_signature",
            "column_type_signature_status",
            "null_encoding",
            "hash_algorithm",
            "verification_strength",
        )
    }


LEGACY_RESULT_SCOPE = "single_execution_signature_only"


def legacy_result_signature(trace: dict[str, Any]) -> dict[str, Any] | None:
    """Return the raw-output hash written by controllers before semantic hashing."""
    evidence = trace.get("execution_state", {}).get("result_evidence", {})
    if not isinstance(evidence, dict) or evidence.get("comparison_scope") != LEGACY_RESULT_SCOPE:
        return None
    if not evidence.get("result_sha256") or evidence.get("result_size_bytes") is None:
        return None
    return {
        "result_sha256": evidence["result_sha256"],
        "result_size_bytes": evidence["result_size_bytes"],
        "hash_algorithm": "sha256",
        "hashed_payload": "raw_psql_csv_output",
        "verification_strength": "byte_identical_output_only",
    }


def compatible_result_signatures(
    before: dict[str, Any], after: dict[str, Any]
) -> bool:
    return all(
        before.get(key) == after.get(key)
        for key in (
            "result_semantics",
            "canonicalization_version",
            "column_type_signature",
            "column_type_signature_status",
            "null_encoding",
            "hash_algorithm",
        )
    )
