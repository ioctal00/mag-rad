from __future__ import annotations

import gzip
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from citracer.agent.collectors import (
    CollectorContext,
    PostgresHookEventCollector,
)
from citracer.agent.config import NodeAgentConfig, parse_agent_config
from citracer.agent.protocol import parse_capture_request
from citracer.agent.runtime import CaptureRuntime
from citracer.control.config import parse_controller_config
from citracer.control.retention import (
    DEFAULT_PRODUCTION_POLICY,
    StorageRetentionPolicy,
    compact_legacy_runs,
    compact_run_directory,
    enforce_retention,
    main as retention_cli_main,
    storage_usage_summary,
)


def _base_controller_raw(root: Path) -> dict[str, object]:
    return {
        "server_id": "controller-test",
        "data_dir": str(root / "data"),
        "live_capture": False,
        "auth_required": False,
        "probe_targets_on_startup": False,
    }


def _make_run(
    runs_dir: Path,
    run_id: str,
    *,
    status: str = "complete",
    created_at_unix: float | None = 1000.0,
    finished_at_unix: float | None = 1010.0,
    payload_bytes: int = 2048,
) -> Path:
    run_dir = runs_dir / run_id
    for sub in ("capture/nodes", "execution", "source", "trace", "views"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    state: dict[str, object] = {
        "schema_version": "citracer-run-state-v1",
        "run_id": run_id,
        "trace_id": run_id,
        "status": status,
        "created_at_unix": created_at_unix,
        "finished_at_unix": finished_at_unix if status not in {"queued", "running"} else None,
    }
    (run_dir / "run.json").write_text(json.dumps(state), encoding="utf-8")
    filler = "x" * max(16, payload_bytes)
    trace_doc = {"document_id": f"doc:{run_id}", "trace_token": run_id, "filler": filler}
    bundle_doc = {"trace_token": run_id, "regional_plans": [], "filler": filler}
    (run_dir / "trace/trace-document.json").write_text(
        json.dumps(trace_doc), encoding="utf-8"
    )
    (run_dir / "source/collector-bundle.json").write_text(
        json.dumps(bundle_doc), encoding="utf-8"
    )
    (run_dir / "views/summary.json").write_text(
        json.dumps({"schema_version": "citracer-run-summary-v1", "trace_token": run_id}),
        encoding="utf-8",
    )
    (run_dir / "views/trace-document.json").write_text(
        json.dumps(trace_doc), encoding="utf-8"
    )
    (run_dir / "views/operator-graph.json").write_text(
        json.dumps({"nodes": [], "filler": filler}), encoding="utf-8"
    )
    (run_dir / "capture/nodes/distributed-capture.json").write_text(
        json.dumps({"schema_version": "citracer-distributed-capture-v1", "nodes": {}}),
        encoding="utf-8",
    )
    raw_node = run_dir / "capture/nodes/eu-worker-1/capture-1"
    raw_node.mkdir(parents=True, exist_ok=True)
    (raw_node / "postgres-hook-events.json").write_text(
        json.dumps({"documents": [], "filler": filler}),
        encoding="utf-8",
    )
    (run_dir / "artifact-index.json").write_text(
        json.dumps(
            {
                "schema_version": "citracer-run-artifacts-v1",
                "run_id": run_id,
                "entry_points": {
                    "collector_bundle": "source/collector-bundle.json",
                    "trace_document": "trace/trace-document.json",
                    "distributed_capture": "capture/nodes/distributed-capture.json",
                },
                "views": {
                    "summary": "views/summary.json",
                    "trace-document": "views/trace-document.json",
                    "operator-graph": "views/operator-graph.json",
                },
            }
        ),
        encoding="utf-8",
    )
    return run_dir


class ControllerRetentionConfigTest(unittest.TestCase):
    def test_defaults_are_none_and_backwards_compatible(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = parse_controller_config(_base_controller_raw(Path(tmp)))
            self.assertIsNone(cfg.max_stored_runs)
            self.assertIsNone(cfg.max_store_bytes)
            self.assertIsNone(cfg.run_retention_seconds)
            self.assertIsNone(cfg.min_free_bytes)

            policy = StorageRetentionPolicy.from_config(cfg)
            self.assertFalse(policy.is_enabled)
            self.assertTrue(DEFAULT_PRODUCTION_POLICY.is_enabled)

    def test_valid_retention_settings_parse_cleanly(self) -> None:
        with TemporaryDirectory() as tmp:
            raw = {
                **_base_controller_raw(Path(tmp)),
                "max_stored_runs": 150,
                "max_store_bytes": 4 * 1024**3,
                "run_retention_seconds": 86400.5,
                "min_free_bytes": 0,
            }
            cfg = parse_controller_config(raw)
            self.assertEqual(cfg.max_stored_runs, 150)
            self.assertEqual(cfg.max_store_bytes, 4 * 1024**3)
            self.assertEqual(cfg.run_retention_seconds, 86400.5)
            self.assertEqual(cfg.min_free_bytes, 0)

            policy = StorageRetentionPolicy.from_config(cfg)
            self.assertTrue(policy.is_enabled)
            self.assertEqual(policy.max_stored_runs, 150)
            self.assertEqual(policy.min_free_bytes, 0)

    def test_invalid_retention_settings_are_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            base = _base_controller_raw(Path(tmp))
            invalid_cases = [
                ({"max_stored_runs": 0}, "max_stored_runs"),
                ({"max_stored_runs": -3}, "max_stored_runs"),
                ({"max_stored_runs": True}, "max_stored_runs"),
                ({"max_stored_runs": 2.5}, "max_stored_runs"),
                ({"max_store_bytes": 0}, "max_store_bytes"),
                ({"max_store_bytes": -100}, "max_store_bytes"),
                ({"max_store_bytes": False}, "max_store_bytes"),
                ({"run_retention_seconds": 0}, "run_retention_seconds"),
                ({"run_retention_seconds": -10.0}, "run_retention_seconds"),
                ({"run_retention_seconds": float("nan")}, "run_retention_seconds"),
                ({"run_retention_seconds": float("inf")}, "run_retention_seconds"),
                ({"run_retention_seconds": True}, "run_retention_seconds"),
                ({"min_free_bytes": -1}, "min_free_bytes"),
                ({"min_free_bytes": True}, "min_free_bytes"),
                ({"min_free_bytes": 1.25}, "min_free_bytes"),
            ]
            for overrides, expected_field in invalid_cases:
                with self.subTest(overrides=overrides):
                    with self.assertRaisesRegex(ValueError, expected_field):
                        parse_controller_config({**base, **overrides})
                    with self.assertRaisesRegex(ValueError, expected_field):
                        StorageRetentionPolicy(**overrides)  # type: ignore[arg-type]


class EnforceRetentionTest(unittest.TestCase):
    def test_storage_usage_summary_counts_active_and_terminal_runs(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            missing_summary = storage_usage_summary(runs_dir)
            self.assertEqual(missing_summary["run_count"], 0)
            self.assertEqual(missing_summary["total_size_bytes"], 0)
            self.assertGreater(missing_summary["fs_total_bytes"], 0)

            _make_run(runs_dir, "20261201T010000.000000Z--q1", status="complete")
            _make_run(runs_dir, "20261201T020000.000000Z--q2", status="failed")
            _make_run(runs_dir, "20261201T030000.000000Z--q3", status="running")
            _make_run(runs_dir, "20261201T040000.000000Z--q4", status="queued")

            summary = storage_usage_summary(runs_dir)
            self.assertEqual(summary["run_count"], 4)
            self.assertEqual(summary["active_run_count"], 2)
            self.assertEqual(summary["terminal_run_count"], 2)
            self.assertGreater(summary["total_size_bytes"], 0)
            self.assertGreater(summary["fs_free_bytes"], 0)

    def test_ttl_eviction_uses_finished_or_created_timestamp(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            _make_run(
                runs_dir,
                "20261201T010000.000000Z--old-finished",
                status="complete",
                created_at_unix=100.0,
                finished_at_unix=200.0,
            )
            _make_run(
                runs_dir,
                "20261201T020000.000000Z--old-created-only",
                status="aborted",
                created_at_unix=250.0,
                finished_at_unix=None,
            )
            _make_run(
                runs_dir,
                "20261201T030000.000000Z--recent",
                status="complete",
                created_at_unix=100.0,
                finished_at_unix=950.0,
            )

            report = enforce_retention(
                runs_dir,
                StorageRetentionPolicy(run_retention_seconds=100.0),
                now_unix=1000.0,
            )

            self.assertEqual(
                report["evicted_run_ids"],
                [
                    "20261201T010000.000000Z--old-finished",
                    "20261201T020000.000000Z--old-created-only",
                ],
            )
            self.assertEqual(report["evicted_count"], 2)
            self.assertEqual(report["remaining_runs"], 1)
            self.assertTrue((runs_dir / "20261201T030000.000000Z--recent").is_dir())

    def test_count_cap_evicts_oldest_terminal_runs_first(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            # Intentionally order timestamps opposite to directory names to verify
            # timestamp precedence and dir-name fallback.
            _make_run(
                runs_dir,
                "run-c",
                status="complete",
                created_at_unix=None,
                finished_at_unix=100.0,
            )
            _make_run(
                runs_dir,
                "run-a",
                status="failed",
                created_at_unix=None,
                finished_at_unix=300.0,
            )
            _make_run(
                runs_dir,
                "run-b",
                status="aborted",
                created_at_unix=200.0,
                finished_at_unix=None,
            )
            _make_run(
                runs_dir,
                "run-0-notimestamp",
                status="complete",
                created_at_unix=None,
                finished_at_unix=None,
            )

            report = enforce_retention(
                runs_dir,
                StorageRetentionPolicy(max_stored_runs=2),
            )

            self.assertEqual(report["evicted_run_ids"], ["run-0-notimestamp", "run-c"])
            self.assertEqual(report["remaining_runs"], 2)
            self.assertTrue((runs_dir / "run-a").is_dir())
            self.assertTrue((runs_dir / "run-b").is_dir())

    def test_byte_cap_and_min_free_bytes_evict_deterministically(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            r1 = _make_run(runs_dir, "run-1", finished_at_unix=100.0, payload_bytes=4000)
            r2 = _make_run(runs_dir, "run-2", finished_at_unix=200.0, payload_bytes=4000)
            r3 = _make_run(runs_dir, "run-3", finished_at_unix=300.0, payload_bytes=4000)
            r4 = _make_run(runs_dir, "run-4", finished_at_unix=400.0, payload_bytes=4000)

            one_run_size = storage_usage_summary(runs_dir)["total_size_bytes"] // 4

            # Cap store bytes to roughly 3 runs -> evicts run-1
            byte_report = enforce_retention(
                runs_dir,
                StorageRetentionPolicy(max_store_bytes=one_run_size * 3 + 200),
            )
            self.assertEqual(byte_report["evicted_run_ids"], ["run-1"])
            self.assertFalse(r1.exists())
            self.assertTrue(r2.exists())

            # Now simulate low free disk space requiring ~2 runs worth of space freed
            fake_usage = SimpleNamespace(
                total=100_000_000,
                used=99_999_000,
                free=1000,
            )
            with patch("citracer.control.retention.shutil.disk_usage", return_value=fake_usage):
                free_report = enforce_retention(
                    runs_dir,
                    StorageRetentionPolicy(min_free_bytes=1000 + one_run_size + 500),
                )

            self.assertEqual(free_report["evicted_run_ids"], ["run-2", "run-3"])
            self.assertFalse(r2.exists())
            self.assertFalse(r3.exists())
            self.assertTrue(r4.exists())

    def test_active_protected_and_malformed_runs_are_never_evicted(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            queued = _make_run(
                runs_dir, "run-queued", status="queued", created_at_unix=10.0
            )
            running = _make_run(
                runs_dir, "run-running", status="running", created_at_unix=20.0
            )
            protected_term = _make_run(
                runs_dir,
                "run-protected",
                status="complete",
                created_at_unix=30.0,
                finished_at_unix=35.0,
            )
            evictable_term = _make_run(
                runs_dir,
                "run-evictable",
                status="complete",
                created_at_unix=40.0,
                finished_at_unix=45.0,
            )
            malformed_missing = runs_dir / "run-missing-json"
            malformed_missing.mkdir(parents=True)
            (malformed_missing / "notes.txt").write_text("do not delete", encoding="utf-8")

            malformed_corrupt = runs_dir / "run-corrupt-json"
            malformed_corrupt.mkdir(parents=True)
            (malformed_corrupt / "run.json").write_text("{corrupt", encoding="utf-8")

            fake_usage = SimpleNamespace(total=10_000_000, used=10_000_000, free=0)
            with patch("citracer.control.retention.shutil.disk_usage", return_value=fake_usage):
                report = enforce_retention(
                    runs_dir,
                    StorageRetentionPolicy(
                        run_retention_seconds=1.0,
                        max_stored_runs=1,
                        max_store_bytes=1,
                        min_free_bytes=10**12,
                    ),
                    protect_run_ids={"run-protected"},
                    now_unix=10_000.0,
                )

            self.assertEqual(report["evicted_run_ids"], ["run-evictable"])
            self.assertFalse(evictable_term.exists())
            self.assertTrue(queued.is_dir())
            self.assertTrue(running.is_dir())
            self.assertTrue(protected_term.is_dir())
            self.assertTrue(malformed_missing.is_dir())
            self.assertTrue(malformed_corrupt.is_dir())


class LegacyRunCompactionTest(unittest.TestCase):
    def test_compact_legacy_runs_dry_run_and_real_compaction_preserve_incomplete_runs(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            complete_dir = _make_run(
                runs_dir,
                "20261201T100000.000000Z--complete",
                status="complete",
                payload_bytes=16_384,
            )
            running_dir = _make_run(
                runs_dir,
                "20261201T110000.000000Z--running",
                status="running",
                payload_bytes=8192,
            )
            failed_dir = _make_run(
                runs_dir,
                "20261201T120000.000000Z--failed",
                status="failed",
                payload_bytes=8192,
            )

            original_trace = json.loads(
                (complete_dir / "trace/trace-document.json").read_text(encoding="utf-8")
            )
            original_bundle = json.loads(
                (complete_dir / "source/collector-bundle.json").read_text(encoding="utf-8")
            )
            before_total = storage_usage_summary(runs_dir)["total_size_bytes"]

            # 1. Dry-run leaves every file untouched while reporting projected savings
            dry = compact_legacy_runs(runs_dir, dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["compacted_runs"], 1)
            self.assertEqual(dry["skipped_runs"], 2)
            self.assertGreater(dry["saved_bytes"], 0)
            self.assertEqual(
                storage_usage_summary(runs_dir)["total_size_bytes"], before_total
            )
            self.assertTrue((complete_dir / "trace/trace-document.json").is_file())
            self.assertTrue((complete_dir / "views/operator-graph.json").is_file())
            self.assertTrue(
                (complete_dir / "capture/nodes/eu-worker-1/capture-1/postgres-hook-events.json").is_file()
            )

            # 2. Real compaction compresses JSONs, prunes duplicate views & raw node dirs,
            # keeps summary.json and distributed-capture.json, and skips incomplete runs!
            real = compact_legacy_runs(runs_dir, dry_run=False)
            self.assertFalse(real["dry_run"])
            self.assertEqual(real["compacted_runs"], 1)
            self.assertEqual(real["skipped_runs"], 2)
            self.assertGreater(real["saved_bytes"], 0)
            self.assertLess(real["after_bytes"], real["before_bytes"])

            # Verify completed run contents
            self.assertFalse((complete_dir / "trace/trace-document.json").exists())
            self.assertFalse((complete_dir / "source/collector-bundle.json").exists())
            self.assertTrue((complete_dir / "trace/trace-document.json.gz").is_file())
            self.assertTrue((complete_dir / "source/collector-bundle.json.gz").is_file())
            with gzip.open(complete_dir / "trace/trace-document.json.gz", "rt", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), original_trace)
            with gzip.open(complete_dir / "source/collector-bundle.json.gz", "rt", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), original_bundle)

            self.assertTrue((complete_dir / "views/summary.json").is_file())
            self.assertFalse((complete_dir / "views/trace-document.json").exists())
            self.assertFalse((complete_dir / "views/operator-graph.json").exists())
            self.assertTrue(
                (complete_dir / "capture/nodes/distributed-capture.json").is_file()
            )
            self.assertFalse((complete_dir / "capture/nodes/eu-worker-1").exists())

            index = json.loads(
                (complete_dir / "artifact-index.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                index["entry_points"]["trace_document"],
                "trace/trace-document.json.gz",
            )
            self.assertEqual(
                index["entry_points"]["collector_bundle"],
                "source/collector-bundle.json.gz",
            )
            self.assertEqual(index["views"], {"summary": "views/summary.json"})

            # Verify incomplete runs were completely untouched
            for untouched in (running_dir, failed_dir):
                self.assertTrue((untouched / "trace/trace-document.json").is_file())
                self.assertTrue((untouched / "source/collector-bundle.json").is_file())
                self.assertTrue((untouched / "views/operator-graph.json").is_file())
                self.assertTrue(
                    (untouched / "capture/nodes/eu-worker-1/capture-1/postgres-hook-events.json").is_file()
                )

            # 3. Idempotent second pass makes zero changes
            second = compact_run_directory(complete_dir)
            self.assertEqual(second["status"], "already_compacted")
            self.assertFalse(second["compacted"])
            self.assertEqual(second["saved_bytes"], 0)

    def test_cli_entrypoint_compacts_and_prunes_runs_directory(self) -> None:
        with TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            _make_run(runs_dir, "20261201T010000.000000Z--r1", finished_at_unix=100.0, payload_bytes=8192)
            _make_run(runs_dir, "20261201T020000.000000Z--r2", finished_at_unix=time.time(), payload_bytes=8192)
            _make_run(runs_dir, "20261201T030000.000000Z--r3", finished_at_unix=time.time() + 10, payload_bytes=8192)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = retention_cli_main(
                    [
                        "--runs-dir",
                        str(runs_dir),
                        "--compact",
                        "--max-runs",
                        "2",
                        "--retention-days",
                        "30",
                    ]
                )
            self.assertEqual(rc, 0)
            output = json.loads(buf.getvalue())
            self.assertEqual(output["compaction"]["compacted_runs"], 3)
            self.assertEqual(output["retention"]["evicted_count"], 1)
            self.assertEqual(output["usage_after"]["run_count"], 2)


class AgentSpoolHygieneTest(unittest.TestCase):
    def test_agent_config_parses_terminal_capture_retention_seconds(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = parse_agent_config(
                {
                    "node_id": "eu-worker-1",
                    "logical_region": "eu",
                    "node_role": "worker",
                    "spool_dir": "spool",
                    "terminal_capture_retention_seconds": 600,
                },
                base_dir=Path(tmp),
            )
            self.assertEqual(cfg.terminal_capture_retention_seconds, 600.0)

            with self.assertRaisesRegex(ValueError, "terminal_capture_retention_seconds"):
                parse_agent_config(
                    {
                        "node_id": "eu-worker-1",
                        "logical_region": "eu",
                        "node_role": "worker",
                        "spool_dir": "spool",
                        "terminal_capture_retention_seconds": 0,
                    },
                    base_dir=Path(tmp),
                )

    def test_startup_sweeps_expired_terminal_captures_and_orphan_archives(self) -> None:
        with TemporaryDirectory() as tmp:
            spool = Path(tmp) / "spool"
            spool.mkdir()

            # Expired completed capture + archive -> must be removed on startup
            expired_dir = spool / "capture-expired"
            expired_dir.mkdir()
            (expired_dir / "clock.json").write_text("{}\n", encoding="utf-8")
            (expired_dir / "capture-manifest.json").write_text(
                json.dumps(
                    {
                        "capture_id": "capture-expired",
                        "status": "complete",
                        "started_at_unix": 100.0,
                        "finished_at_unix": 120.0,
                        "collector_names": ["clock"],
                        "artifacts": [],
                    }
                ),
                encoding="utf-8",
            )
            (spool / "capture-expired.tar.gz").write_bytes(b"stale-archive")

            # Orphan archive and partial archive -> must be removed on startup
            (spool / "capture-orphan.tar.gz").write_bytes(b"orphan-archive")
            (spool / "capture-crash.tar.gz.partial").write_bytes(b"partial-archive")

            # Interrupted active capture -> aborted with fresh timestamp, preserved!
            active_dir = spool / "capture-interrupted"
            active_dir.mkdir()
            (active_dir / "clock.json").write_text("{}\n", encoding="utf-8")
            (active_dir / "capture-manifest.json").write_text(
                json.dumps(
                    {
                        "capture_id": "capture-interrupted",
                        "status": "active",
                        "started_at_unix": 100.0,
                        "collector_names": ["clock"],
                        "artifacts": [],
                    }
                ),
                encoding="utf-8",
            )

            cfg = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=spool,
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
                terminal_capture_retention_seconds=60.0,
            )
            runtime = CaptureRuntime(cfg)
            try:
                self.assertFalse(expired_dir.exists())
                self.assertFalse((spool / "capture-expired.tar.gz").exists())
                self.assertFalse((spool / "capture-orphan.tar.gz").exists())
                self.assertFalse((spool / "capture-crash.tar.gz.partial").exists())
                self.assertEqual(runtime.status("capture-interrupted")["status"], "aborted")
            finally:
                runtime.close()

    def test_start_evicts_abandoned_terminal_captures_to_fit_max_spool_bytes(self) -> None:
        with TemporaryDirectory() as tmp:
            spool = Path(tmp) / "spool"
            cfg = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=spool,
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
                max_archive_bytes=1200,
                max_spool_bytes=2200,
                terminal_capture_retention_seconds=3600.0,
            )
            runtime = CaptureRuntime(cfg)
            try:
                req1 = parse_capture_request(
                    {"capture_id": "cap-1", "collectors": [{"name": "clock"}]},
                    max_ttl_seconds=60,
                )
                runtime.start(req1)
                runtime.stop("cap-1")
                # Inflate completed capture-1 so spool has > (2200 - 1200 = 1000) bytes
                (spool / "cap-1" / "payload.bin").write_bytes(b"a" * 900)
                self.assertGreater(
                    runtime.health()["spool"]["usage_bytes"],
                    cfg.max_spool_bytes - cfg.max_archive_bytes,
                )

                # Starting cap-2 automatically evicts abandoned terminal cap-1
                req2 = parse_capture_request(
                    {"capture_id": "cap-2", "collectors": [{"name": "clock"}]},
                    max_ttl_seconds=60,
                )
                started = runtime.start(req2)
                self.assertEqual(started["status"], "active")
                self.assertFalse((spool / "cap-1").exists())
                with self.assertRaises(KeyError):
                    runtime.status("cap-1")

                # Active cap-2 is NEVER evicted if a concurrent cap-3 exceeds budget
                (spool / "cap-2" / "active.bin").write_bytes(b"b" * 1100)
                req3 = parse_capture_request(
                    {"capture_id": "cap-3", "collectors": [{"name": "clock"}]},
                    max_ttl_seconds=60,
                )
                with self.assertRaisesRegex(ValueError, "spool budget exhausted"):
                    runtime.start(req3)
                self.assertEqual(runtime.status("cap-2")["status"], "active")
                runtime.stop("cap-2")
            finally:
                runtime.close()

    def test_consuming_hook_collector_cleans_stale_temp_and_oversized_batches(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()

            stale_tmp = hook_spool / ".citracer-batch-999-1-1.tmp"
            stale_tmp.write_bytes(b"abandoned-partial-batch")
            old_mtime = time.time() - 300.0
            os.utime(stale_tmp, (old_mtime, old_mtime))

            cfg = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                max_archive_bytes=300,
            )
            running = PostgresHookEventCollector().start(
                CollectorContext(cfg, "cap-oversize", (), capture_dir),
                {"mode": "worker", "consume": True, "flush_wait_seconds": 0},
            )
            self.assertFalse(stale_tmp.exists())

            oversize_batch = hook_spool / "citracer-batch-huge.jsonl"
            huge_event = {
                "schema_version": 1,
                "source": "postgres_executor_hook",
                "backend_pid": 42,
                "backend_started_at_unix": 90.0,
                "application_name": "citus_internal gpid=77",
                "database_oid": 1,
                "user_oid": 10,
                "query_id": 100,
                "global_pid": 77,
                "nesting_level": 0,
                "started_at_unix": 100.0,
                "finished_at_unix": 100.5,
                "duration_ms": 500.0,
                "status": "completed",
                "plan": {
                    "Query Text": "SELECT '" + ("z" * 1000) + "'",
                    "Plan": {"Node Type": "Result"},
                },
            }
            oversize_batch.write_text(json.dumps(huge_event) + "\n", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "exceed capture limit"):
                running.stop()
            self.assertFalse(oversize_batch.exists())


if __name__ == "__main__":
    unittest.main()
