from __future__ import annotations

import gzip
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from citracer.agent.cli import capture_id_for_node
from citracer.control.config import parse_controller_config
from citracer.control.http import ControllerHTTPServer
from citracer.control.runtime import ControllerRuntime
from citracer.control.store import (
    RunStore,
    read_json_maybe_gz,
    write_json_atomic,
    write_json_gz_atomic,
)
from citracer.control.views import (
    FRONTEND_VIEW_NAMES,
    project_frontend_view,
    summary_view,
)
from citracer.core.model import canonical_json_cache
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


EXPECTED_15_VIEWS = (
    "trace-document",
    "diagnosis",
    "execution-account",
    "operator-graph",
    "placement-graph",
    "timeline",
    "plan-templates",
    "distributed-stages",
    "intermediate-results",
    "canonical-snapshot",
    "context-snapshot",
    "evidence-ledger",
    "diagnostic-metrics",
    "metrics",
    "summary",
)


def make_config(root: Path):
    parsed = parse_controller_config(
        {
            "server_id": "controller-storage-test",
            "data_dir": str(root / "data"),
            "nodes_file": str(root / "nodes.json"),
            "auth_required": False,
            "probe_targets_on_startup": False,
            "targets": [
                {
                    "target_id": "gac",
                    "node_id": "gac-1",
                    "database": "analytics",
                }
            ],
        }
    )
    return replace(parsed, bind_host="127.0.0.1", port=0)


def populate_raw_node_capture_tree(
    output_dir: Path,
    captures: dict[str, str],
    *,
    payload_documents: int = 24,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / ".collection.lock").write_bytes(b"")
    write_json_atomic(output_dir / ".collection.json", captures)
    nodes_manifest: dict[str, Any] = {}
    for node_id, capture_id in sorted(captures.items()):
        capture_dir = output_dir / node_id / capture_id
        capture_dir.mkdir(parents=True, exist_ok=True)
        hook_events = {
            "schema_version": "citracer-hook-events-v1",
            "node_id": node_id,
            "capture_id": capture_id,
            "events": [
                {
                    "seq": idx,
                    "backend_pid": 7000 + idx,
                    "event_kind": "executor_end",
                    "plan": {
                        "Node Type": "Aggregate",
                        "Actual Rows": 100 + idx,
                        "Actual Total Time": 12.5 + idx * 0.1,
                        "Shared Hit Blocks": 64,
                        "Plans": [
                            {
                                "Node Type": "Seq Scan",
                                "Relation Name": f"events_{102000 + idx}",
                                "Actual Rows": 2048,
                                "Actual Total Time": 8.2,
                            }
                        ],
                    },
                }
                for idx in range(payload_documents)
            ],
        }
        write_json_atomic(capture_dir / "postgres-hook-events.json", hook_events)
        write_json_atomic(
            capture_dir / "postgres-metadata.json",
            {"node_id": node_id, "capture_id": capture_id, "settings": {"work_mem": "64MB"}},
        )
        activity_lines = "\n".join(
            json.dumps(
                {
                    "sample": idx,
                    "node_id": node_id,
                    "pid": 7000 + (idx % 4),
                    "wait_event_type": "Client",
                    "state": "active",
                }
            )
            for idx in range(payload_documents * 2)
        )
        (capture_dir / "postgres-activity.jsonl").write_text(
            activity_lines + "\n", encoding="utf-8"
        )
        write_json_atomic(
            capture_dir / ".checkpoint.json",
            {"capture_id": capture_id, "verified": True},
        )
        nodes_manifest[node_id] = {
            "capture": {"status": "complete", "capture_id": capture_id, "node": {"node_id": node_id}},
            "archive": None,
            "archive_retained": False,
            "remote_cleanup": {"status": "deleted"},
        }
    return {
        "schema_version": "citracer-distributed-capture-v1",
        "nodes": nodes_manifest,
        "failures": {},
        "complete": True,
        "requested_node_count": len(captures),
        "collected_node_count": len(captures),
    }


class StorageCoordinator:
    def __init__(self, *, payload_documents: int = 24, fail_collect: bool = False) -> None:
        self.payload_documents = payload_documents
        self.fail_collect = fail_collect

    def health(self) -> dict[str, Any]:
        return {
            "gac-1": {
                "node": {"node_role": "gac"},
                "enabled_collectors": ["postgres_activity", "postgres_hook_events"],
            },
            "eu-coord-1": {
                "node": {"node_role": "coordinator"},
                "enabled_collectors": ["postgres_activity", "postgres_hook_events"],
            },
            "eu-worker-1": {
                "node": {"node_role": "worker"},
                "enabled_collectors": ["postgres_activity", "postgres_hook_events"],
            },
            "eu-worker-2": {
                "node": {"node_role": "worker"},
                "enabled_collectors": ["postgres_activity", "postgres_hook_events"],
            },
        }

    def calibrate_clocks(
        self,
        *,
        samples: int = 3,
        tolerate_failures: bool = False,
    ) -> dict[str, Any]:
        return {}

    def start(self, requests: dict[str, dict[str, Any]]) -> dict[str, Any]:
        return {
            node: {"capture_id": request["capture_id"]}
            for node, request in requests.items()
        }

    def stop_and_collect(
        self,
        captures: dict[str, str],
        output_dir: Path,
        *,
        delete_remote: bool,
        retain_archives: bool = True,
    ) -> dict[str, Any]:
        manifest = populate_raw_node_capture_tree(
            output_dir,
            captures,
            payload_documents=self.payload_documents,
        )
        if self.fail_collect:
            raise RuntimeError("simulated archive verification transport failure")
        return manifest


class StorageExecutor:
    def __init__(self, *, sha256_char: str = "a") -> None:
        self.sha256_char = sha256_char

    def execute(
        self,
        target: object,
        sql: str,
        trace_id: str,
        run_dir: Path,
        *,
        timeout_seconds: float,
        session_settings: dict[str, str] | None = None,
        result_semantics: str | None = None,
    ) -> dict[str, Any]:
        result_csv = run_dir / "execution" / "result.csv"
        result_csv.write_text("count\n3200\n", encoding="utf-8")
        document = {
            "status": "complete",
            "duration_ms": 18.4,
            "result_sha256": self.sha256_char * 64,
            "result_size_bytes": result_csv.stat().st_size,
            "result_line_count": 2,
            "result_row_count": 1,
            "result_semantics": result_semantics or "scalar",
            "result_semantics_source": "declared" if result_semantics else "inferred_single_cell",
            "canonicalization_version": "psql-csv-semantic-v1",
            "column_type_signature": "b" * 64,
            "column_type_signature_status": "observed",
            "column_types": [{"name": "count", "type": "bigint"}],
            "null_encoding": "psql_null_marker_v1",
            "hash_algorithm": "sha256",
            "verification_strength": "strong",
        }
        write_json_atomic(run_dir / "execution" / "execution.json", document)
        return document


def realistic_multi_shard_bundle(*, shard_count: int = 32) -> dict[str, Any]:
    task_rows = tuple(120 + (index % 8) * 35 for index in range(shard_count))
    bundle = trace_bundle(task_rows=task_rows)
    bundle["regional_plans"][0]["plan"]["Plan"]["Distributed Query"]["Job"][
        "Task Count"
    ] = shard_count
    return bundle


def legacy_view_documents(
    trace: dict[str, Any],
    execution: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    return {
        "trace-document": trace,
        "diagnosis": trace["diagnosis_overview"],
        "execution-account": trace["execution_account"],
        "operator-graph": trace["operator_execution_graph"],
        "placement-graph": trace["runtime_placement_graph"],
        "timeline": trace["temporal_execution_view"],
        "plan-templates": trace["plan_template_view"],
        "distributed-stages": trace["distributed_stage_view"],
        "intermediate-results": trace["intermediate_result_graph"],
        "canonical-snapshot": trace["canonical_snapshot"],
        "context-snapshot": trace["context_snapshot"],
        "evidence-ledger": trace["evidence_ledger"],
        "diagnostic-metrics": trace["diagnostic_metrics"],
        "metrics": {
            "schema_version": "citracer-metric-view-v1",
            "trace_token": trace["trace_token"],
            "execution": execution,
            "execution_state": trace["execution_state"],
            "regime_characterization": trace["regime_characterization"],
            "diagnostic_metrics": trace["diagnostic_metrics"],
            "evidence_coverage": trace["evidence_coverage"],
            "correlation": trace["capture_context"].get("correlation", {}),
            "capture_diagnostics": trace["capture_context"].get("capture_diagnostics", {}),
        },
        "summary": summary_view(trace, execution),
    }


def directory_size_bytes(root: Path) -> int:
    return sum(item.stat().st_size for item in root.rglob("*") if item.is_file())


def wait_for_terminal(runtime: ControllerRuntime, run_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    state = runtime.status(run_id)
    while state["status"] not in {"complete", "failed", "aborted"}:
        if time.monotonic() >= deadline:
            raise AssertionError(f"run {run_id} did not terminate within {timeout}s")
        state = runtime.wait(run_id, after_revision=int(state["revision"]), timeout_seconds=0.5)
    return state


def test_store_gzip_helpers_and_path_safety(tmp_path: Path) -> None:
    payload = {"trace_token": "run-1", "items": [{"id": idx, "label": "node" * 20} for idx in range(50)]}

    gz_path = tmp_path / "nested" / "document.json.gz"
    write_json_gz_atomic(gz_path, payload)
    assert gz_path.is_file()
    assert gz_path.read_bytes()[:2] == b"\x1f\x8b"
    assert read_json_maybe_gz(gz_path) == payload
    assert read_json_maybe_gz(tmp_path / "nested" / "document.json") == payload

    cached_gz_path = tmp_path / "cached" / "document.json.gz"
    with canonical_json_cache():
        write_json_gz_atomic(cached_gz_path, payload, cache_children=True)
    assert read_json_maybe_gz(cached_gz_path) == payload

    plain_path = tmp_path / "legacy" / "plain.json"
    plain_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(plain_path, payload)
    assert read_json_maybe_gz(plain_path) == payload
    assert read_json_maybe_gz(tmp_path / "legacy" / "plain.json.gz") == payload

    with pytest.raises(FileNotFoundError):
        read_json_maybe_gz(tmp_path / "missing" / "absent.json")

    store = RunStore(tmp_path / "store")
    state = store.create({"target_id": "gac", "sql": "SELECT 1", "label": "safety"})
    run_id = state["run_id"]
    run_dir = store.path(run_id)
    write_json_gz_atomic(run_dir / "trace" / "trace-document.json.gz", payload)
    assert store.artifact_path(run_id, "trace/trace-document.json") == (
        run_dir / "trace" / "trace-document.json.gz"
    ).resolve()
    assert store.artifact_path(run_id, "trace/trace-document.json.gz") == (
        run_dir / "trace" / "trace-document.json.gz"
    ).resolve()

    outside = tmp_path / "outside.json.gz"
    write_json_gz_atomic(outside, {"secret": True})
    (run_dir / "source" / "escape.json.gz").symlink_to(outside)
    with pytest.raises(ValueError, match="leaves the run directory"):
        store.artifact_path(run_id, "source/escape.json")


def test_per_run_disk_footprint_dramatically_reduced_on_realistic_fixture(tmp_path: Path) -> None:
    bundle_template = realistic_multi_shard_bundle(shard_count=32)

    def fake_assemble(capture_root: Path, *, trace_token: str, capture_membership_token: str, execution_context: dict[str, Any]) -> dict[str, Any]:
        assembled = deepcopy(bundle_template)
        assembled["trace_token"] = trace_token
        for regional in assembled["regional_plans"]:
            regional["application_name"] = f"{trace_token}-{regional['region']}"
        assembled["execution_context"] = execution_context
        return assembled

    coordinator = StorageCoordinator(payload_documents=32)
    runtime = ControllerRuntime(
        make_config(tmp_path),
        coordinator=coordinator,
        query_executor=StorageExecutor(),
    )
    try:
        with patch("citracer.control.runtime.assemble_trace_bundle", side_effect=fake_assemble):
            submitted = runtime.submit(
                {
                    "target_id": "gac",
                    "label": "realistic-32-shard",
                    "sql": "SELECT tenant_id, count(*) FROM public.events GROUP BY tenant_id",
                }
            )
            state = wait_for_terminal(runtime, submitted["run_id"])
        assert state["status"] == "complete", state.get("error")
        assert state["evidence_status"] == "complete"

        run_id = state["run_id"]
        optimized_dir = runtime.store.path(run_id)
        optimized_bytes = directory_size_bytes(optimized_dir)

        assert (optimized_dir / "source" / "collector-bundle.json.gz").is_file()
        assert (optimized_dir / "trace" / "trace-document.json.gz").is_file()
        assert not (optimized_dir / "source" / "collector-bundle.json").exists()
        assert not (optimized_dir / "trace" / "trace-document.json").exists()
        assert [p.name for p in (optimized_dir / "views").iterdir()] == ["summary.json"]
        assert [p.name for p in (optimized_dir / "capture" / "nodes").iterdir()] == [
            "distributed-capture.json"
        ]

        # Build the exact pre-optimization layout from the identical artifacts for byte-for-byte comparison.
        legacy_dir = tmp_path / "legacy-run"
        shutil.copytree(optimized_dir, legacy_dir)
        stored_bundle = read_json_maybe_gz(optimized_dir / "source" / "collector-bundle.json.gz")
        stored_trace = read_json_maybe_gz(optimized_dir / "trace" / "trace-document.json.gz")
        stored_execution = read_json_maybe_gz(optimized_dir / "execution" / "execution.json")

        (legacy_dir / "source" / "collector-bundle.json.gz").unlink()
        (legacy_dir / "trace" / "trace-document.json.gz").unlink()
        write_json_atomic(legacy_dir / "source" / "collector-bundle.json", stored_bundle)
        write_json_atomic(legacy_dir / "trace" / "trace-document.json", stored_trace)
        for view_name, document in legacy_view_documents(stored_trace, stored_execution).items():
            write_json_atomic(legacy_dir / "views" / f"{view_name}.json", document)
        captures = read_json_maybe_gz(optimized_dir / "capture" / "state.json")["captures"]
        manifest = populate_raw_node_capture_tree(
            legacy_dir / "capture" / "nodes",
            captures,
            payload_documents=32,
        )
        write_json_atomic(legacy_dir / "capture" / "nodes" / "distributed-capture.json", manifest)

        legacy_bytes = directory_size_bytes(legacy_dir)
        reduction_factor = legacy_bytes / optimized_bytes
        print(
            f"\n[storage-benchmark] 32-shard run: legacy={legacy_bytes:,} bytes, "
            f"optimized={optimized_bytes:,} bytes, reduction={reduction_factor:.2f}x"
        )

        # Realistic 32-shard run drops from multi-MB uncompressed duplicates to ~tens of KB (>25x smaller).
        assert optimized_bytes < legacy_bytes
        assert reduction_factor > 25.0, (
            f"expected >25x storage reduction, got {reduction_factor:.2f}x "
            f"(legacy={legacy_bytes} bytes, optimized={optimized_bytes} bytes)"
        )
    finally:
        runtime.close()


def test_all_15_views_and_transparent_gzip_http_downloads(tmp_path: Path) -> None:
    assert tuple(FRONTEND_VIEW_NAMES) == EXPECTED_15_VIEWS
    assert len(FRONTEND_VIEW_NAMES) == 15

    bundle_template = realistic_multi_shard_bundle(shard_count=12)

    def fake_assemble(capture_root: Path, *, trace_token: str, capture_membership_token: str, execution_context: dict[str, Any]) -> dict[str, Any]:
        assembled = deepcopy(bundle_template)
        assembled["trace_token"] = trace_token
        for regional in assembled["regional_plans"]:
            regional["application_name"] = f"{trace_token}-{regional['region']}"
        assembled["execution_context"] = execution_context
        return assembled

    runtime = ControllerRuntime(
        make_config(tmp_path),
        coordinator=StorageCoordinator(payload_documents=8),
        query_executor=StorageExecutor(),
    )
    server = ControllerHTTPServer(runtime, None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    try:
        with patch("citracer.control.runtime.assemble_trace_bundle", side_effect=fake_assemble):
            run_ids: list[str] = []
            for label in ("before-run", "after-run"):
                req = urllib.request.Request(
                    f"{base}/v1/runs",
                    data=json.dumps(
                        {
                            "target_id": "gac",
                            "label": label,
                            "sql": "SELECT tenant_id, count(*) FROM public.events GROUP BY tenant_id",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    submitted = json.loads(resp.read())
                state = wait_for_terminal(runtime, submitted["run_id"])
                assert state["status"] == "complete", state.get("error")
                run_ids.append(state["run_id"])

        run_id = run_ids[0]
        run_dir = runtime.store.path(run_id)
        stored_trace = read_json_maybe_gz(run_dir / "trace" / "trace-document.json.gz")
        stored_bundle = read_json_maybe_gz(run_dir / "source" / "collector-bundle.json.gz")
        stored_execution = read_json_maybe_gz(run_dir / "execution" / "execution.json")
        expected_views = legacy_view_documents(stored_trace, stored_execution)

        for name in EXPECTED_15_VIEWS:
            assert project_frontend_view(name, stored_trace, stored_execution) == expected_views[name]
            with urllib.request.urlopen(
                f"{base}/v1/runs/{run_id}/views/{name}", timeout=5
            ) as resp:
                assert resp.status == 200
                assert resp.headers.get_content_type() == "application/json"
                served_view = json.loads(resp.read())
            assert served_view == expected_views[name], f"view mismatch for {name}"

        # Serving all 15 views on demand must NOT write redundant files into views/.
        assert [p.name for p in (run_dir / "views").iterdir()] == ["summary.json"]

        with pytest.raises(urllib.error.HTTPError) as unknown_view:
            urllib.request.urlopen(f"{base}/v1/runs/{run_id}/views/not-a-view", timeout=5)
        assert unknown_view.value.code == 404
        unknown_view.value.close()

        # Verify dynamic artifact index lists actual stored .json.gz files.
        with urllib.request.urlopen(f"{base}/v1/runs/{run_id}/artifacts", timeout=5) as resp:
            index_payload = json.loads(resp.read())
        by_path = {entry["path"]: entry for entry in index_payload["artifacts"]}
        assert "trace/trace-document.json.gz" in by_path
        assert "source/collector-bundle.json.gz" in by_path
        assert "trace/trace-document.json" not in by_path
        assert "source/collector-bundle.json" not in by_path
        assert by_path["trace/trace-document.json.gz"]["media_type"] == "application/gzip"
        assert by_path["source/collector-bundle.json.gz"]["media_type"] == "application/gzip"

        # Verify both .json.gz (raw gzip) and legacy .json (transparently decompressed) downloads.
        for stem, expected_doc in (
            ("trace/trace-document", stored_trace),
            ("source/collector-bundle", stored_bundle),
        ):
            gz_disk_path = run_dir / f"{stem}.json.gz"
            with urllib.request.urlopen(
                f"{base}/v1/runs/{run_id}/artifacts/{stem}.json.gz", timeout=5
            ) as gz_resp:
                raw_gz = gz_resp.read()
                assert gz_resp.headers.get_content_type() == "application/gzip"
                assert int(gz_resp.headers["Content-Length"]) == gz_disk_path.stat().st_size
                assert f'filename="{gz_disk_path.name}"' in gz_resp.headers["Content-Disposition"]
                assert raw_gz[:2] == b"\x1f\x8b"
                assert json.loads(gzip.decompress(raw_gz)) == expected_doc

            plain_name = f"{Path(stem).name}.json"
            with urllib.request.urlopen(
                f"{base}/v1/runs/{run_id}/artifacts/{stem}.json", timeout=5
            ) as plain_resp:
                raw_plain = plain_resp.read()
                assert plain_resp.headers.get_content_type() == "application/json"
                assert int(plain_resp.headers["Content-Length"]) == len(raw_plain)
                assert f'filename="{plain_name}"' in plain_resp.headers["Content-Disposition"]
                assert raw_plain[:1] == b"{"
                assert json.loads(raw_plain) == expected_doc

        # Verify POST /v1/comparisons works across compressed runs and stores compressed comparison artifact.
        compare_req = urllib.request.Request(
            f"{base}/v1/comparisons",
            data=json.dumps(
                {
                    "before_run_id": run_ids[0],
                    "after_run_id": run_ids[1],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(compare_req, timeout=5) as compare_resp:
            assert compare_resp.status == 201
            comparison_doc = json.loads(compare_resp.read())
        artifact_ref = comparison_doc["controller_comparison"]["artifact_ref"]
        assert artifact_ref.startswith(f"run:{run_ids[1]}:comparisons/")
        assert artifact_ref.endswith(".json.gz")
        comp_rel_gz = artifact_ref.split(":", 2)[2]
        comp_rel_plain = comp_rel_gz[:-3]
        with urllib.request.urlopen(
            f"{base}/v1/runs/{run_ids[1]}/artifacts/{comp_rel_plain}", timeout=5
        ) as comp_plain_resp:
            assert comp_plain_resp.headers.get_content_type() == "application/json"
            assert json.loads(comp_plain_resp.read())["diff_id"] == comparison_doc["diff_id"]
    finally:
        server.shutdown()
        server.server_close()
        runtime.close()
        thread.join(timeout=2)


def test_legacy_uncompressed_run_directory_compatibility(tmp_path: Path) -> None:
    runtime = ControllerRuntime(
        make_config(tmp_path),
        coordinator=StorageCoordinator(payload_documents=4),
        query_executor=StorageExecutor(),
    )
    server = ControllerHTTPServer(runtime, None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    try:
        # 1. Construct a legacy uncompressed run directory (no .gz files anywhere).
        legacy_request = runtime.parse_run_request(
            {
                "target_id": "gac",
                "label": "legacy-uncompressed",
                "sql": "SELECT count(*) FROM events",
            }
        )
        legacy_state = runtime.store.create(legacy_request)
        legacy_id = legacy_state["run_id"]
        legacy_dir = runtime.store.path(legacy_id)

        execution = StorageExecutor().execute(
            None,
            legacy_request["sql"],
            legacy_id,
            legacy_dir,
            timeout_seconds=30.0,
        )
        bundle = trace_bundle()
        bundle["trace_token"] = legacy_id
        for regional in bundle["regional_plans"]:
            regional["application_name"] = f"{legacy_id}-{regional['region']}"
        bundle["execution_context"] = {
            "query_identity": legacy_request["query_identity"],
            "result_evidence": execution,
        }
        trace = build_trace_document(bundle, source_bundle_ref="source/collector-bundle.json")

        write_json_atomic(legacy_dir / "source" / "collector-bundle.json", bundle)
        write_json_atomic(legacy_dir / "trace" / "trace-document.json", trace)
        # Pre-populate one legacy materialized view file and omit the other 14 to test both paths!
        write_json_atomic(
            legacy_dir / "views" / "diagnosis.json",
            trace["diagnosis_overview"],
        )
        runtime.store.update(
            legacy_id,
            status="complete",
            phase="complete",
            progress=1.0,
            execution=execution,
            evidence_status="complete",
        )

        expected_views = legacy_view_documents(trace, execution)
        for name in EXPECTED_15_VIEWS:
            with urllib.request.urlopen(
                f"{base}/v1/runs/{legacy_id}/views/{name}", timeout=5
            ) as resp:
                assert json.loads(resp.read()) == expected_views[name]

        with urllib.request.urlopen(
            f"{base}/v1/runs/{legacy_id}/artifacts/trace/trace-document.json", timeout=5
        ) as resp:
            assert resp.headers.get_content_type() == "application/json"
            assert json.loads(resp.read()) == trace

        # 2. Submit a modern compressed run and compare legacy vs modern run!
        def fake_assemble(capture_root: Path, *, trace_token: str, capture_membership_token: str, execution_context: dict[str, Any]) -> dict[str, Any]:
            modern = trace_bundle()
            modern["trace_token"] = trace_token
            for regional in modern["regional_plans"]:
                regional["application_name"] = f"{trace_token}-{regional['region']}"
            modern["execution_context"] = execution_context
            return modern

        with patch("citracer.control.runtime.assemble_trace_bundle", side_effect=fake_assemble):
            submitted = runtime.submit(
                {
                    "target_id": "gac",
                    "label": "modern-compressed",
                    "sql": "SELECT count(*) FROM events",
                }
            )
            modern_state = wait_for_terminal(runtime, submitted["run_id"])
            assert modern_state["status"] == "complete"

        comparison = runtime.compare_runs(
            {
                "before_run_id": legacy_id,
                "after_run_id": modern_state["run_id"],
            }
        )
        assert comparison["outcome"]["result_contract"]["status"] == "equivalent"
    finally:
        server.shutdown()
        server.server_close()
        runtime.close()
        thread.join(timeout=2)


def test_capture_pruning_keeps_incomplete_and_failed_runs_resumable(tmp_path: Path) -> None:
    # 1. Failed collection run: raw capture/nodes/<node>/ directories must remain intact.
    failing_coordinator = StorageCoordinator(payload_documents=6, fail_collect=True)
    runtime = ControllerRuntime(
        make_config(tmp_path),
        coordinator=failing_coordinator,
        query_executor=StorageExecutor(),
    )
    try:
        submitted_failed = runtime.submit(
            {
                "target_id": "gac",
                "label": "collection-failure",
                "sql": "SELECT count(*) FROM events",
            }
        )
        failed_state = wait_for_terminal(runtime, submitted_failed["run_id"])
        assert failed_state["status"] == "failed"
        failed_dir = runtime.store.path(failed_state["run_id"])
        for meta in ("node-health.json", "requests.json", "state.json", "clock-alignment.json"):
            assert (failed_dir / "capture" / meta).is_file(), meta
        for node_id in ("gac-1", "eu-coord-1", "eu-worker-1", "eu-worker-2"):
            capture_id = capture_id_for_node(failed_state["run_id"], node_id)
            assert (
                failed_dir
                / "capture"
                / "nodes"
                / node_id
                / capture_id
                / "postgres-hook-events.json"
            ).is_file()

        # 2. Partial-evidence run (status == "complete", evidence_status == "partial"):
        #    must keep capture/nodes/<node>/ intact so resume_collection can re-collect!
        failing_coordinator.fail_collect = False

        def partial_bundle(capture_root: Path, *, trace_token: str, capture_membership_token: str, execution_context: dict[str, Any]) -> dict[str, Any]:
            partial = trace_bundle()
            partial["trace_token"] = trace_token
            for regional in partial["regional_plans"]:
                regional["application_name"] = f"{trace_token}-{regional['region']}"
            partial["execution_context"] = execution_context
            partial["instrumentation"]["capture_quality"] = {
                "status": "partial",
                "hook_loss_nodes": ["eu-worker-1"],
            }
            return partial

        with patch("citracer.control.runtime.assemble_trace_bundle", side_effect=partial_bundle):
            submitted_partial = runtime.submit(
                {
                    "target_id": "gac",
                    "label": "partial-evidence",
                    "sql": "SELECT count(*) FROM events",
                }
            )
            partial_state = wait_for_terminal(runtime, submitted_partial["run_id"])

        assert partial_state["status"] == "complete"
        assert partial_state["evidence_status"] == "partial"
        partial_id = partial_state["run_id"]
        partial_dir = runtime.store.path(partial_id)
        assert (partial_dir / "source" / "collector-bundle.json.gz").is_file()
        assert (partial_dir / "trace" / "trace-document.json.gz").is_file()
        assert (partial_dir / "capture" / "nodes" / "distributed-capture.json").is_file()
        # Raw per-node directories MUST still exist because evidence_status == "partial"!
        for node_id in ("gac-1", "eu-coord-1", "eu-worker-1", "eu-worker-2"):
            capture_id = capture_id_for_node(partial_id, node_id)
            assert (
                partial_dir
                / "capture"
                / "nodes"
                / node_id
                / capture_id
                / "postgres-hook-events.json"
            ).is_file()

        # 3. Resume collection on the partial run so it completes with full evidence:
        #    raw per-node subdirectories are THEN pruned while preserving distributed-capture.json
        #    and top-level capture/*.json metadata!
        def complete_bundle(capture_root: Path, *, trace_token: str, capture_membership_token: str, execution_context: dict[str, Any]) -> dict[str, Any]:
            complete = trace_bundle()
            complete["trace_token"] = trace_token
            for regional in complete["regional_plans"]:
                regional["application_name"] = f"{trace_token}-{regional['region']}"
            complete["execution_context"] = execution_context
            return complete

        with (
            patch.object(
                runtime.query_executor,
                "execute",
                side_effect=AssertionError("resume_collection must not re-execute SQL"),
            ),
            patch("citracer.control.runtime.assemble_trace_bundle", side_effect=complete_bundle),
        ):
            runtime.resume_collection(partial_id)
            recovered_state = wait_for_terminal(runtime, partial_id)

        assert recovered_state["status"] == "complete"
        assert recovered_state["evidence_status"] == "complete"
        assert (partial_dir / "source" / "collector-bundle.json.gz").is_file()
        assert (partial_dir / "trace" / "trace-document.json.gz").is_file()
        assert [p.name for p in (partial_dir / "capture" / "nodes").iterdir()] == [
            "distributed-capture.json"
        ]
        for meta in ("node-health.json", "requests.json", "state.json", "clock-alignment.json"):
            assert (partial_dir / "capture" / meta).is_file(), meta
    finally:
        runtime.close()
