from __future__ import annotations

import hashlib
import io
import json
import tarfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from citracer.agent.assemble import (
    activity_interval_for_document,
    all_declared_tasks_are_coordinator_local,
    assemble_trace_bundle,
    direct_citus_global_pid,
    infer_global_pid,
    infer_regional_global_pids,
    load_node_payloads,
    normalize_fdw_async_context,
    planned_task_hashes_by_lineage,
    regional_document_belongs,
    regional_internal_documents,
    resolve_regional_candidate_ambiguity,
    require_consistent_direct_global_pid,
    sampled_global_pids_for_document,
    summarize_capture_quality,
    worker_document_is_task_evidence,
)
from citracer.agent.cli import capture_id_for_node, prepare_requests, single_plan_document
from citracer.agent.client import (
    DistributedCaptureCoordinator,
    NodeAgentClient,
    NodeEndpoint,
    safe_extract_tar_gz,
)
from citracer.agent.collectors import (
    CollectorContext,
    PostgresCaptureWindow,
    PostgresHookEventCollector,
    PostgresMetadataCollector,
    activity_sql,
    citus_topology_sql,
    decode_hook_event_plan,
    hook_event_document,
    hook_lifecycle_document,
    hook_document_selected,
    metadata_sql,
    remove_prior_hook_batches,
    wait_for_hook_spool_guard_clear,
)
from citracer.agent.config import NodeAgentConfig, parse_agent_config
from citracer.agent.http import AgentHTTPServer
from citracer.agent.hardware import (
    HARDWARE_INVENTORY_SCHEMA,
    build_hardware_context,
    collect_hardware_inventory,
)
from citracer.agent.plan_compare import compare_plan_documents
from citracer.agent.postgres_logs import (
    extract_auto_explain_documents,
    select_documents,
)
from citracer.agent.protocol import parse_capture_request
from citracer.agent.runtime import CaptureRuntime, recover_hook_events
from citracer.core.sql import trace_application_name
from citracer.reconstruction.plans import correlation_sql_hash
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class AgentConfigTest(unittest.TestCase):
    def test_hardware_inventory_is_stable_across_dynamic_frequency_changes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            proc = root / "proc"
            sys = root / "sys"
            proc.mkdir()
            (proc / "meminfo").write_text("MemTotal:       8388608 kB\n", encoding="utf-8")
            (proc / "cpuinfo").write_text(
                """processor : 0
physical id : 0
core id : 0
model name : Example vCPU
cpu MHz : 2200.000

processor : 1
physical id : 0
core id : 0
model name : Example vCPU
cpu MHz : 2100.000
""",
                encoding="utf-8",
            )
            for index, frequency in ((0, "2200000\n"), (1, "2100000\n")):
                cpu = sys / f"devices/system/cpu/cpu{index}"
                (cpu / "topology").mkdir(parents=True)
                (cpu / "cpufreq").mkdir()
                (cpu / "topology/physical_package_id").write_text("0\n", encoding="utf-8")
                (cpu / "topology/core_id").write_text("0\n", encoding="utf-8")
                (cpu / "cpufreq/cpuinfo_max_freq").write_text("3000000\n", encoding="utf-8")
                (cpu / "cpufreq/scaling_cur_freq").write_text(frequency, encoding="utf-8")
            block = sys / "class/block/vda"
            (block / "queue").mkdir(parents=True)
            (block / "device").mkdir()
            (block / "size").write_text("2048\n", encoding="utf-8")
            (block / "queue/rotational").write_text("0\n", encoding="utf-8")
            (block / "queue/logical_block_size").write_text("512\n", encoding="utf-8")
            (block / "queue/physical_block_size").write_text("4096\n", encoding="utf-8")
            (block / "device/model").write_text("Virtual Disk\n", encoding="utf-8")
            interface = sys / "class/net/eth0"
            interface.mkdir(parents=True)
            (interface / "type").write_text("1\n", encoding="utf-8")
            (interface / "mtu").write_text("1500\n", encoding="utf-8")
            (interface / "speed").write_text("10000\n", encoding="utf-8")
            (interface / "operstate").write_text("up\n", encoding="utf-8")

            first = collect_hardware_inventory(
                {"node_id": "worker-1", "node_role": "worker"},
                proc_root=proc,
                sys_root=sys,
            )
            (sys / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq").write_text(
                "1800000\n", encoding="utf-8"
            )
            (interface / "operstate").write_text("down\n", encoding="utf-8")
            second = collect_hardware_inventory(
                {"node_id": "worker-1", "node_role": "worker"},
                proc_root=proc,
                sys_root=sys,
            )

            self.assertEqual(first["schema_version"], HARDWARE_INVENTORY_SCHEMA)
            self.assertEqual(first["inventory_id"], second["inventory_id"])
            self.assertEqual(
                first["stable"]["memory"]["capacity_bytes"]["value"],
                8 * 1024**3,
            )
            self.assertEqual(first["stable"]["cpu"]["vcpu_count"]["value"], 2)
            self.assertEqual(
                first["stable"]["cpu"]["guest_visible_core_count"]["value"], 1
            )
            self.assertEqual(
                first["stable"]["cpu"]["physical_host_core_count"]["availability"],
                "unsupported",
            )
            self.assertEqual(
                first["stable"]["storage"]["devices"][0]["medium"]["value"],
                "non_rotational_or_virtual",
            )
            self.assertEqual(
                first["sampled_state"]["network"]["interfaces"][0][
                    "negotiated_speed_mbps"
                ],
                10000,
            )
            self.assertNotEqual(first["sampled_state"], second["sampled_state"])

    def test_cluster_hardware_context_retains_partial_node_failure(self) -> None:
        inventory = {
            "schema_version": HARDWARE_INVENTORY_SCHEMA,
            "inventory_id": "hardware-node:one",
            "node": {"node_id": "node-a"},
            "stable": {"memory": {}},
        }
        context = build_hardware_context(
            {
                "node-a": inventory,
                "node-b": {"status": "hardware_inventory_failed", "error": "offline"},
            }
        )

        self.assertEqual(context["hardware"]["availability"], "partial")
        self.assertIn("node-a", context["hardware"]["nodes"])
        self.assertIn("node-b", context["hardware"]["failures"])

    def test_node_capture_id_is_deterministic_and_bounded(self) -> None:
        value = capture_id_for_node("r" * 100, "worker-" + "x" * 100)

        self.assertLessEqual(len(value), 128)
        self.assertEqual(value, capture_id_for_node("r" * 100, "worker-" + "x" * 100))

    def test_single_plan_document_rejects_ambiguous_collector_artifact(self) -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "plans.json"
            path.write_text(json.dumps({"documents": [{}, {}]}), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "exactly one selected plan"):
                single_plan_document(path)

    def test_config_is_allowlist_based(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = parse_agent_config(
                {
                    "node_id": "eu-worker-1",
                    "logical_region": "eu",
                    "node_role": "worker",
                    "spool_dir": "spool",
                    "allowed_databases": ["app"],
                    "enabled_collectors": ["clock", "postgres_activity"],
                },
                base_dir=root,
            )

            self.assertEqual(config.allowed_databases, ("app",))
            self.assertEqual(config.spool_dir, root / "spool")
            self.assertFalse(config.allow_broad_capture_windows)
            self.assertEqual(config.max_broad_capture_seconds, 120.0)
            self.assertEqual(config.max_spool_bytes, 1024 * 1024 * 1024)
            with self.assertRaisesRegex(ValueError, "database is not allowed"):
                config.validate_database("analytics")

    def test_config_rejects_spool_budget_smaller_than_one_archive(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_spool_bytes"):
            parse_agent_config(
                {
                    "node_id": "eu-worker-1",
                    "logical_region": "eu",
                    "node_role": "worker",
                    "spool_dir": "spool",
                    "max_archive_bytes": 1024,
                    "max_spool_bytes": 512,
                }
            )

    def test_hook_collector_rejects_broad_window_without_admin_opt_in(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )

            with self.assertRaisesRegex(ValueError, "broad PostgreSQL hook capture"):
                PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                        ttl_seconds=300,
                    ),
                    {
                        "mode": "regional",
                        "database": "app",
                        "activation": "window_all",
                    },
                )

    def test_hook_collector_allows_bounded_citus_internal_window(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )

            with patch.object(
                PostgresCaptureWindow,
                "start",
                autospec=True,
                return_value={"status": "started"},
            ) as start:
                running = PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                        ttl_seconds=300,
                    ),
                    {
                        "mode": "worker",
                        "database": "app",
                        "activation": "window_citus",
                    },
                )

            self.assertFalse(start.call_args.args[0].include_untraced)
            self.assertTrue(start.call_args.args[0].include_citus_internal)
            with patch.object(
                PostgresCaptureWindow,
                "stop",
                autospec=True,
                return_value={"status": "stopped"},
            ):
                running.stop()

    def test_metadata_collector_disables_hook_capture_for_its_session(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture_dir = root / "capture"
            capture_dir.mkdir()
            config = NodeAgentConfig(
                node_id="eu-coord-1",
                logical_region="eu",
                node_role="coordinator",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_metadata"}),
            )

            with patch("citracer.agent.collectors.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = '{"extensions": []}'
                run.return_value.stderr = ""
                PostgresMetadataCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                        ttl_seconds=30,
                    ),
                    {"database": "app"},
                )

            environment = run.call_args.kwargs["env"]
            self.assertTrue(environment["PGAPPNAME"].startswith("citracer_agent_metadata_"))
            self.assertIn("citracer.enabled=off", environment["PGOPTIONS"])

    def test_hook_collector_caps_opted_in_broad_window_ttl(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                allow_broad_capture_windows=True,
                max_broad_capture_seconds=45,
            )

            with patch.object(
                PostgresCaptureWindow,
                "start",
                autospec=True,
                return_value={"status": "started"},
            ) as start:
                running = PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                        ttl_seconds=300,
                    ),
                    {
                        "mode": "regional",
                        "database": "app",
                        "activation": "window_all",
                    },
                )

            self.assertEqual(start.call_args.args[0].ttl_seconds, 45)
            self.assertTrue(start.call_args.args[0].include_untraced)
            self.assertTrue(start.call_args.args[0].include_citus_internal)
            with patch.object(
                PostgresCaptureWindow,
                "stop",
                autospec=True,
                return_value={"status": "stopped"},
            ):
                running.stop()

    def test_request_rejects_unknown_fields_and_unsafe_identifiers(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown capture request fields"):
            parse_capture_request(
                {"collectors": [{"name": "clock"}], "command": "rm -rf /"},
                max_ttl_seconds=60,
            )
        with self.assertRaisesRegex(ValueError, "invalid trace token"):
            parse_capture_request(
                {
                    "trace_tokens": ["trace token with spaces"],
                    "collectors": [{"name": "clock"}],
                },
                max_ttl_seconds=60,
            )

    def test_prepare_requests_selects_database_and_mode_from_node_role(self) -> None:
        requests = prepare_requests(
            {
                "gac-1": {
                    "node": {"node_role": "gac"},
                    "enabled_collectors": ["postgres_hook_events"],
                },
                "eu-coord": {
                    "node": {"node_role": "coordinator"},
                    "enabled_collectors": ["postgres_hook_events"],
                },
                "eu-worker": {
                    "node": {"node_role": "worker"},
                    "enabled_collectors": ["postgres_hook_events"],
                },
            },
            trace_token="trace-a",
            gac_database="analytics",
            regional_database="app",
            interval_seconds=0.05,
            ttl_seconds=90,
        )

        self.assertEqual(
            [item["name"] for item in requests["gac-1"]["collectors"]],
            ["clock", "postgres_metadata", "postgres_hook_events"],
        )
        self.assertEqual(
            requests["gac-1"]["collectors"][-1]["options"]["database"],
            "analytics",
        )
        self.assertEqual(
            requests["eu-coord"]["collectors"][-1]["options"]["mode"],
            "regional",
        )
        self.assertEqual(
            requests["eu-worker"]["collectors"][-1]["options"]["mode"],
            "worker",
        )
        self.assertEqual(requests["eu-worker"]["collectors"][-1]["name"], "postgres_hook_events")
        self.assertEqual(
            requests["gac-1"]["collectors"][-1]["options"]["activation"],
            "session_trace",
        )
        self.assertEqual(
            requests["eu-coord"]["collectors"][-1]["options"]["activation"],
            "session_trace",
        )
        self.assertEqual(
            requests["eu-worker"]["collectors"][-1]["options"]["activation"],
            "window_citus",
        )
        self.assertTrue(
            requests["eu-worker"]["collectors"][-1]["options"]["consume"]
        )
        self.assertNotIn(
            "postgres_auto_explain",
            [item["name"] for item in requests["eu-worker"]["collectors"]],
        )
        self.assertNotIn(
            "postgres_auto_explain",
            [item["name"] for item in requests["gac-1"]["collectors"]],
        )

    def test_prepare_requests_adds_activity_sampling_only_when_requested(self) -> None:
        requests = prepare_requests(
            {
                "gac-1": {
                    "node": {"node_role": "gac"},
                    "enabled_collectors": [
                        "postgres_activity",
                        "postgres_hook_events",
                    ],
                }
            },
            trace_token="trace-a",
            gac_database="analytics",
            regional_database="app",
            interval_seconds=0.125,
            ttl_seconds=90,
            activity_sampling=True,
        )

        activity = requests["gac-1"]["collectors"][2]
        self.assertEqual(activity["name"], "postgres_activity")
        self.assertEqual(activity["options"]["database"], "analytics")
        self.assertEqual(activity["options"]["mode"], "gac")
        self.assertEqual(activity["options"]["interval_seconds"], 0.125)

    def test_prepare_requests_prefers_exact_propagated_worker_capture(self) -> None:
        requests = prepare_requests(
            {
                "eu-coord": {
                    "node": {"node_role": "coordinator"},
                    "enabled_collectors": ["postgres_hook_events"],
                    "hook_capture": {
                        "available": True,
                        "activation_modes": ["session_trace", "propagated_trace"],
                        "capabilities": {
                            "exact_citus_set_local_propagation": True,
                            "exact_citus_trace_acceptance": True,
                        },
                    },
                },
                "eu-worker": {
                    "node": {"node_role": "worker"},
                    "enabled_collectors": ["postgres_hook_events"],
                    "hook_capture": {
                        "available": True,
                        "activation_modes": ["session_trace", "propagated_trace"],
                        "capabilities": {
                            "exact_citus_set_local_propagation": False,
                            "exact_citus_trace_acceptance": True,
                        },
                    },
                },
            },
            trace_token="trace-a",
            gac_database="analytics",
            regional_database="app",
            interval_seconds=0.05,
            ttl_seconds=90,
        )

        self.assertEqual(
            requests["eu-worker"]["collectors"][-1]["options"]["activation"],
            "propagated_trace",
        )

    def test_prepare_requests_falls_back_when_one_worker_lacks_capabilities(self) -> None:
        exact_hook = {
            "available": True,
            "activation_modes": ["session_trace", "propagated_trace", "window_citus"],
            "capabilities": {
                "exact_citus_set_local_propagation": True,
                "exact_citus_trace_acceptance": True,
            },
        }
        requests = prepare_requests(
            {
                "eu-coord": {
                    "node": {"node_role": "coordinator"},
                    "enabled_collectors": ["postgres_hook_events"],
                    "hook_capture": exact_hook,
                },
                "eu-worker-1": {
                    "node": {"node_role": "worker"},
                    "enabled_collectors": ["postgres_hook_events"],
                    "hook_capture": exact_hook,
                },
                "eu-worker-2": {
                    "node": {"node_role": "worker"},
                    "enabled_collectors": ["postgres_hook_events"],
                    "hook_capture": {
                        "available": True,
                        "activation_modes": ["session_trace", "window_citus"],
                        "capabilities": None,
                    },
                },
            },
            trace_token="trace-a",
            gac_database="analytics",
            regional_database="app",
            interval_seconds=0.05,
            ttl_seconds=90,
        )

        self.assertEqual(
            requests["eu-worker-1"]["collectors"][-1]["options"]["activation"],
            "window_citus",
        )
        self.assertEqual(
            requests["eu-worker-2"]["collectors"][-1]["options"]["activation"],
            "window_citus",
        )

    def test_prepare_requests_rejects_unadvertised_broad_capture(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not permit required hook activation"):
            prepare_requests(
                {
                    "eu-worker": {
                        "node": {"node_role": "worker"},
                        "enabled_collectors": ["postgres_hook_events"],
                        "hook_capture": {
                            "available": True,
                            "activation_modes": ["session_trace"],
                        },
                    }
                },
                trace_token="trace-a",
                gac_database="analytics",
                regional_database="app",
                interval_seconds=0.05,
                ttl_seconds=90,
            )

    def test_prepare_requests_can_crosscheck_hook_with_auto_explain(self) -> None:
        requests = prepare_requests(
            {
                "eu-worker": {
                    "node": {"node_role": "worker"},
                    "enabled_collectors": [
                        "postgres_hook_events",
                        "postgres_auto_explain",
                    ],
                }
            },
            trace_token="trace-a",
            gac_database="analytics",
            regional_database="app",
            interval_seconds=0.05,
            ttl_seconds=90,
            auto_explain_crosscheck=True,
        )

        names = [item["name"] for item in requests["eu-worker"]["collectors"]]
        self.assertIn("postgres_hook_events", names)
        self.assertIn("postgres_auto_explain", names)


class AgentCollectorTest(unittest.TestCase):
    def test_hook_event_schema_pins_direct_citus_identity_contract(self) -> None:
        schema = json.loads(
            (Path(__file__).parents[1] / "schemas/postgres-plan-event.schema.json")
            .read_text(encoding="utf-8")
        )

        self.assertEqual(schema["properties"]["schema_version"], {"const": 9})
        for field in ("capture_mode", "trace_propagation_status"):
            self.assertIn(field, schema["required"])
            self.assertIn(field, schema["properties"])
        for field in (
            "global_pid_source",
            "citus_backend_global_pid",
            "global_pid_consistent",
        ):
            self.assertIn(field, schema["required"])
            self.assertIn(field, schema["properties"])

    def test_queue_status_schema_pins_target_admission_counters(self) -> None:
        schema = json.loads(
            (Path(__file__).parents[1] / "schemas/postgres-plan-queue-status.schema.json")
            .read_text(encoding="utf-8")
        )

        self.assertEqual(schema["properties"]["schema_version"], {"const": 4})
        for field in (
            "queued_events",
            "capture_peak_depth",
            "target_enqueue_waits",
            "target_enqueue_wait_ms",
            "target_enqueue_timeouts",
        ):
            self.assertIn(field, schema["required"])
            self.assertIn(field, schema["properties"])

    def test_executor_lifecycle_schema_and_normalization(self) -> None:
        schema = json.loads(
            (
                Path(__file__).parents[1]
                / "schemas/postgres-executor-lifecycle-event.schema.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(schema["properties"]["schema_version"], {"const": 2})
        self.assertEqual(
            schema["properties"]["status"]["enum"],
            ["started", "completed", "aborted"],
        )

        document = hook_lifecycle_document(lifecycle_event(22, "aborted"))
        self.assertEqual(document["capture_source"], "postgres_executor_lifecycle")
        self.assertEqual(document["status"], "aborted")
        self.assertEqual(document["reason"], "executor_run_error")

    def test_regional_session_accepts_propagated_fdw_trace_marker(self) -> None:
        trace_token = "20260821T120000.000000Z--query"
        document = {
            "trace_id": trace_application_name(trace_token),
            "capture_window_id": None,
            "application_name": trace_application_name(trace_token),
            "global_pid": 123,
        }

        self.assertTrue(
            hook_document_selected(document, "regional", (trace_token,))
        )
        self.assertFalse(
            hook_document_selected(document, "regional", ("another-trace",))
        )

    def test_regional_window_accepts_fdw_event_without_propagated_application_name(
        self,
    ) -> None:
        document = {
            "trace_id": None,
            "capture_window_id": "capture-a",
            "application_name": "postgres_fdw",
            "global_pid": None,
        }

        self.assertTrue(
            hook_document_selected(
                document,
                "regional",
                ("capture-a",),
                require_capture_membership=True,
            )
        )
        self.assertFalse(
            hook_document_selected(
                document,
                "regional",
                ("capture-b",),
                require_capture_membership=True,
            )
        )

    def test_worker_propagated_capture_requires_exact_trace_identity(self) -> None:
        trace_token = "trace-a"
        selected = {
            "trace_id": trace_application_name(trace_token),
            "application_name": "citus_internal gpid=42",
            "global_pid": 42,
        }
        other_trace = {
            **selected,
            "trace_id": trace_application_name("trace-b"),
        }

        self.assertTrue(
            hook_document_selected(
                selected,
                "worker",
                (trace_token,),
                require_exact_trace_identity=True,
            )
        )
        self.assertFalse(
            hook_document_selected(
                other_trace,
                "worker",
                (trace_token,),
                require_exact_trace_identity=True,
            )
        )

    def test_capture_quality_is_partial_when_hook_loss_is_not_measurable(self) -> None:
        quality = summarize_capture_quality(
            {
                "worker-a": {
                    "plan_source": "postgres_executor_hook",
                    "capture_diagnostics": [
                        {
                            "artifact": "postgres-hook-events.json",
                            "queue_status_delta": None,
                        }
                    ],
                }
            },
            {"nodes": {"worker-a": {}}, "failures": {}},
        )

        self.assertEqual(quality["status"], "partial")
        self.assertEqual(quality["hook_loss_unknown_nodes"], ["worker-a"])

    def test_capture_quality_reports_auto_explain_fallback(self) -> None:
        quality = summarize_capture_quality(
            {
                "worker-a": {
                    "plan_source": "postgres_auto_explain",
                    "capture_diagnostics": [],
                }
            },
            {"nodes": {"worker-a": {}}, "failures": {}},
        )

        self.assertEqual(quality["status"], "partial")
        self.assertEqual(quality["auto_explain_fallback_nodes"], ["worker-a"])

    def test_capture_quality_fails_closed_on_classification_invariant(self) -> None:
        quality = summarize_capture_quality(
            {
                "worker-a": {
                    "plan_source": "postgres_executor_hook",
                    "capture_diagnostics": [
                        {
                            "artifact": "postgres-hook-events.json",
                            "queue_status_delta": {"loss_observed": False},
                            "event_classification": {"invariant_satisfied": False},
                        }
                    ],
                }
            },
            {"nodes": {"worker-a": {}}, "failures": {}},
        )

        self.assertEqual(quality["status"], "partial")
        self.assertEqual(
            quality["classification_invariant_failure_nodes"], ["worker-a"]
        )

    def test_hook_decoder_accepts_native_postgresql_explain_json_list(self) -> None:
        plan = {"Plan": {"Node Type": "Result", "Actual Rows": 1}}
        event = {
            "plan_format": "postgres_explain_json",
            "plan_payload": json.dumps([plan]),
        }

        decoded, adapter = decode_hook_event_plan(event)

        self.assertEqual(decoded, plan)
        self.assertIsNone(adapter)

    def test_activity_sql_is_generated_from_mode_and_tokens(self) -> None:
        regional = activity_sql("regional", ("trace-a", "trace-b"))
        worker = activity_sql("worker", ())

        self.assertIn("FROM pg_stat_activity AS a", regional)
        self.assertNotIn("citus_stat_activity", regional)
        self.assertIn(trace_application_name("trace-a"), regional)
        self.assertIn(trace_application_name("trace-b"), regional)
        self.assertNotIn("WHERE TRUE", regional)
        self.assertIn(
            "'global_pid', citus_calculate_gpid(citus_nodeid_for_gpid(citus_backend_gpid()), a.pid)",
            regional,
        )
        self.assertIn("'client_addr', host(a.client_addr)", regional)
        self.assertIn("'client_port', a.client_port", regional)
        self.assertIn("'wait_event_type', a.wait_event_type", regional)
        self.assertIn("pg_blocking_pids(a.pid)", regional)
        self.assertIn("citus_internal gpid=%", worker)
        self.assertNotIn("trace-a", worker)
        self.assertIn("'query', NULL::text", regional)

    def test_activity_query_text_requires_explicit_opt_in(self) -> None:
        sql = activity_sql("regional", ("trace-a",), include_query_text=True)

        self.assertIn("regexp_replace(a.query", sql)

    def test_worker_window_rejects_event_from_before_capture_membership(self) -> None:
        current = hook_event_document(
            {
                **hook_event(2, 20),
                "trace_id": None,
                "capture_window_id": "capture-a",
            }
        )
        stale = hook_event_document(hook_event(3, 30))

        self.assertTrue(
            hook_document_selected(
                current,
                "worker",
                ("capture-a",),
                require_capture_membership=True,
            )
        )
        self.assertFalse(
            hook_document_selected(
                stale,
                "worker",
                ("capture-a",),
                require_capture_membership=True,
            )
        )

    def test_regional_activity_supplies_direct_citus_global_pid_and_interval(self) -> None:
        samples = [
            {
                "sampled_at_unix": 10.0,
                "activities": [
                    {
                        "pid": 501,
                        "global_pid": 9001,
                        "application_name": "trace-a-fdw",
                        "state": "active",
                        "wait_event_type": "IO",
                        "wait_event": "DataFileRead",
                        "leader_pid": 500,
                        "backend_type": "client backend",
                        "blocking_pids": [],
                        "query_started_at_unix": 9.5,
                    }
                ],
            },
            {
                "sampled_at_unix": 10.1,
                "activities": [
                    {
                        "pid": 501,
                        "global_pid": 9001,
                        "application_name": "trace-a-fdw",
                        "state": "active",
                        "wait_event_type": None,
                        "wait_event": None,
                        "leader_pid": 500,
                        "backend_type": "client backend",
                        "blocking_pids": [],
                        "query_started_at_unix": 9.5,
                    }
                ],
            },
            {"sampled_at_unix": 10.2, "activities": []},
        ]
        document = {"pid": 501, "application_name": "trace-a-fdw"}

        self.assertEqual(
            sampled_global_pids_for_document(samples, document, "trace-a"),
            {9001},
        )
        self.assertEqual(
            activity_interval_for_document(
                samples,
                document,
                global_pid=9001,
                source="citus_stat_activity",
            ),
            {
                "query_started_at_unix": 9.5,
                "first_seen_at_unix": 10.0,
                "last_seen_at_unix": 10.1,
                "next_absent_at_unix": 10.2,
                "sample_count": 2,
                "source": "citus_stat_activity",
                "activity_profile": {
                    "state_sample_counts": {"active": 2},
                    "wait_sample_counts": [
                        {
                            "wait_event_type": "IO",
                            "wait_event": "DataFileRead",
                            "sample_count": 1,
                        }
                    ],
                    "active_without_instrumented_wait_sample_count": 1,
                    "blocking_pids": [],
                    "leader_pids": [500],
                    "backend_types": ["client backend"],
                    "interpretation": (
                        "An active sample without a wait event means no instrumented wait "
                        "was observed; it is not attributed to CPU."
                    ),
                },
            },
        )

    def test_activity_samples_are_bounded_to_the_statement_interval(self) -> None:
        samples = [
            {
                "sampled_at_unix": 10.0,
                "activities": [
                    {
                        "pid": 501,
                        "global_pid": 9001,
                        "application_name": "trace-a-fdw",
                    }
                ],
            },
            {
                "sampled_at_unix": 20.0,
                "activities": [
                    {
                        "pid": 501,
                        "global_pid": 9002,
                        "application_name": "trace-a-fdw",
                    }
                ],
            },
        ]
        document = {
            "pid": 501,
            "application_name": "trace-a-fdw",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }

        self.assertEqual(
            sampled_global_pids_for_document(samples, document, "trace-a"),
            {9001},
        )

    def test_duplicate_regional_sql_requires_one_activity_identified_candidate(self) -> None:
        node = {"node_id": "eu-coord", "logical_region": "eu"}
        first = {
            "pid": 501,
            "application_name": "trace-a-fdw",
            "correlation_text_sha256": "same",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }
        second = {
            "pid": 502,
            "application_name": "unrelated",
            "correlation_text_sha256": "same",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }
        payloads = {
            "eu-coord": {
                "activity_samples": [
                    {
                        "sampled_at_unix": 10.0,
                        "activities": [
                            {
                                "pid": 501,
                                "global_pid": 9001,
                                "application_name": "trace-a-fdw",
                            }
                        ],
                    }
                ]
            }
        }

        selected = resolve_regional_candidate_ambiguity(
            [(node, first), (node, second)],
            payloads,
            "trace-a",
            Counter({("eu", "same", None): 1}),
        )

        self.assertEqual(selected, [(node, first)])

    def test_duplicate_regional_sql_uses_gac_fdw_socket_lineage(self) -> None:
        node = {
            "node_id": "eu-coord",
            "logical_region": "eu",
            "database_endpoint": "10.0.0.20",
        }
        traced = {
            "pid": 501,
            "correlation_text_sha256": "same",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }
        foreign = {
            "pid": 502,
            "correlation_text_sha256": "same",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }
        payloads = {
            "eu-coord": {
                "activity_samples": [
                    {
                        "sampled_at_unix": 10.0,
                        "activities": [
                            {
                                "pid": 501,
                                "client_addr": "10.0.0.10",
                                "client_port": 35123,
                            },
                            {
                                "pid": 502,
                                "client_addr": "10.0.0.10",
                                "client_port": 35124,
                            },
                        ],
                    }
                ]
            }
        }
        observation = {
            "availability": "observed",
            "fdw_branches": [
                {
                    "availability": "observed",
                    "local_address": "10.0.0.10",
                    "local_port": 35123,
                    "remote_address": "10.0.0.20",
                    "remote_port": 5432,
                }
            ],
        }

        selected = resolve_regional_candidate_ambiguity(
            [(node, traced), (node, foreign)],
            payloads,
            "trace-a",
            Counter({("eu", "same", None): 1}),
            gac_network_observation=observation,
        )

        self.assertEqual(selected, [(node, traced)])

    def test_selected_postgres_fdw_backend_exposes_sampled_global_pid(self) -> None:
        document = {
            "pid": 501,
            "application_name": "postgres_fdw",
            "started_at_unix": 9.0,
            "completed_at_unix": 11.0,
        }
        samples = [
            {
                "sampled_at_unix": 10.0,
                "activities": [
                    {
                        "pid": 501,
                        "global_pid": 9001,
                        "application_name": "postgres_fdw",
                    },
                    {
                        "pid": 502,
                        "global_pid": 9002,
                        "application_name": "postgres_fdw",
                    },
                ],
            }
        ]

        self.assertEqual(
            sampled_global_pids_for_document(samples, document, None),
            {9001},
        )

    def test_regional_cursor_wrapper_is_not_part_of_remote_sql_identity(self) -> None:
        remote_sql = "SELECT 'eu'::text, count(*) FROM public.tenants"
        document = {
            "capture_window_id": "capture-a",
            "plan": {
                "Query Text": f"DECLARE c1 CURSOR FOR {remote_sql}",
                "Plan": {"Node Type": "Custom Scan"},
            },
        }

        self.assertTrue(
            regional_document_belongs(
                document,
                {hashlib.sha256(remote_sql.encode("utf-8")).hexdigest()},
            )
        )

    def test_nested_regional_events_follow_their_parent_statement_sequence(self) -> None:
        node = {"node_id": "eu-coord", "logical_region": "eu"}
        first_root = {
            "pid": 501,
            "nesting_level": 0,
            "backend_statement_sequence": 10,
            "statement_kind": "fdw_cursor",
        }
        second_root = {
            "pid": 501,
            "nesting_level": 0,
            "backend_statement_sequence": 20,
            "statement_kind": "fdw_cursor",
        }
        first_stage = {
            "pid": 501,
            "nesting_level": 1,
            "backend_statement_sequence": 11,
            "parent_backend_statement_sequence": 10,
        }
        first_transfer = {
            "pid": 501,
            "nesting_level": 2,
            "backend_statement_sequence": 12,
            "parent_backend_statement_sequence": 11,
        }
        second_stage = {
            "pid": 501,
            "nesting_level": 1,
            "backend_statement_sequence": 21,
            "parent_backend_statement_sequence": 20,
        }
        documents = [
            (node, first_root),
            (node, second_root),
            (node, first_stage),
            (node, first_transfer),
            (node, second_stage),
        ]

        self.assertEqual(
            regional_internal_documents(node, first_root, documents),
            [first_stage, first_transfer],
        )
        self.assertEqual(
            regional_internal_documents(node, second_root, documents),
            [second_stage],
        )

    def test_duplicate_regional_sql_without_direct_identity_is_rejected(self) -> None:
        node = {"node_id": "eu-coord", "logical_region": "eu"}
        candidates = [
            (
                node,
                {
                    "pid": pid,
                    "correlation_text_sha256": "same",
                },
            )
            for pid in (501, 502)
        ]

        with self.assertRaisesRegex(ValueError, "indistinguishable executions"):
            resolve_regional_candidate_ambiguity(
                candidates,
                {},
                "trace-a",
                Counter({("eu", "same", None): 1}),
            )

    def test_repeated_expected_fdw_invocations_require_cursor_identity(self) -> None:
        node = {"node_id": "eu-coord", "logical_region": "eu"}
        candidates = [
            (node, {"pid": pid, "correlation_text_sha256": "same"})
            for pid in (501, 502)
        ]

        with self.assertRaisesRegex(ValueError, "without cursor identity"):
            resolve_regional_candidate_ambiguity(
                candidates,
                {},
                "trace-a",
                Counter({("eu", "same", None): 2}),
            )

    def test_remote_sql_hash_does_not_cross_region_boundary(self) -> None:
        candidate = (
            {"node_id": "us-coord", "logical_region": "us"},
            {"pid": 501, "correlation_text_sha256": "same"},
        )

        selected = resolve_regional_candidate_ambiguity(
            [candidate],
            {},
            "trace-a",
            Counter({("eu", "same", None): 1}),
        )

        self.assertEqual(selected, [])

    def test_repeated_remote_sql_keeps_distinct_fdw_cursor_invocations(self) -> None:
        node = {"node_id": "eu-coord", "logical_region": "eu"}
        remote_sql = "SELECT tenant_id FROM public.events"
        candidates = [
            (
                node,
                {
                    "pid": 501,
                    "plan": {
                        "Query Text": f"DECLARE c{cursor} CURSOR FOR {remote_sql}",
                        "Plan": {"Node Type": "Custom Scan"},
                    },
                },
            )
            for cursor in (1, 2)
        ]
        remote_hash = correlation_sql_hash(remote_sql)

        selected = resolve_regional_candidate_ambiguity(
            candidates,
            {},
            "trace-a",
            Counter({("eu", remote_hash, 1): 1, ("eu", remote_hash, 2): 1}),
        )

        self.assertEqual(selected, candidates)

    def test_rescanned_cursor_on_single_fdw_socket_backend_is_selected(self) -> None:
        node = {
            "node_id": "eu-coord",
            "logical_region": "eu",
            "database_endpoint": "10.0.0.20",
        }
        remote_sql = "SELECT ps_suppkey FROM public.partsupp WHERE ps_partkey = $1"
        remote_hash = correlation_sql_hash(remote_sql)
        rescan_a = {
            "pid": 501,
            "database_oid": 16384,
            "backend_started_at_unix": 100.0,
            "backend_statement_sequence": 10,
            "fdw_cursor_number": 10,
            "correlation_text_sha256": remote_hash,
            "started_at_unix": 9.0,
            "completed_at_unix": 10.0,
        }
        rescan_b = {
            **rescan_a,
            "backend_statement_sequence": 11,
            "started_at_unix": 10.1,
            "completed_at_unix": 11.0,
        }
        unrelated = {
            "pid": 999,
            "database_oid": 16384,
            "backend_started_at_unix": 100.0,
            "backend_statement_sequence": 1,
            "fdw_cursor_number": 10,
            "correlation_text_sha256": remote_hash,
            "started_at_unix": 9.5,
            "completed_at_unix": 10.5,
        }
        payloads = {
            "eu-coord": {
                "activity_samples": [
                    {
                        "sampled_at_unix": 10.0,
                        "activities": [
                            {"pid": 501, "client_addr": "10.0.0.10", "client_port": 35123},
                            {"pid": 999, "client_addr": "10.0.0.10", "client_port": 35999},
                        ],
                    },
                    {
                        "sampled_at_unix": 10.5,
                        "activities": [
                            {"pid": 501, "client_addr": "10.0.0.10", "client_port": 35123},
                            {"pid": 999, "client_addr": "10.0.0.10", "client_port": 35999},
                        ],
                    },
                ]
            }
        }
        observation = {
            "availability": "observed",
            "fdw_branches": [
                {
                    "availability": "observed",
                    "local_address": "10.0.0.10",
                    "local_port": 35123,
                    "remote_address": "10.0.0.20",
                    "remote_port": 5432,
                }
            ],
        }

        selected = resolve_regional_candidate_ambiguity(
            [(node, rescan_a), (node, rescan_b), (node, unrelated)],
            payloads,
            "trace-a",
            Counter({("eu", remote_hash, 10): 1}),
            gac_network_observation=observation,
        )

        self.assertEqual(selected, [(node, rescan_a), (node, rescan_b)])

        # Without socket/sampled disambiguation, mixed backends must still be rejected.
        with self.assertRaisesRegex(ValueError, "does not uniquely identify"):
            resolve_regional_candidate_ambiguity(
                [(node, rescan_a), (node, unrelated)],
                {},
                "trace-a",
                Counter({("eu", remote_hash, 10): 1}),
            )

    def test_auto_explain_is_parsed_and_filtered_locally(self) -> None:
        log = """
2026-08-14 [epoch=100.500] [123] [app=trace-a-eu] LOG:  duration: 12.500 ms  plan:
{
  "Query Text": "SELECT 1",
  "Plan": {"Node Type": "Result", "Actual Rows": 1}
}
2026-08-14 [epoch=100.700] [124] [app=other] LOG:  duration: 8.000 ms  plan:
{
  "Query Text": "SELECT 2",
  "Plan": {"Node Type": "Result", "Actual Rows": 1}
}
""".strip()

        documents = extract_auto_explain_documents(log)
        selected = select_documents(documents, mode="regional", trace_tokens=("trace-a",))

        self.assertEqual(len(documents), 2)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["plan"]["Query Text"], "SELECT 1")
        self.assertEqual(selected[0]["correlation_method"], "application_name")
        self.assertAlmostEqual(selected[0]["started_at_unix"], 100.4875)

    def test_auto_explain_can_correlate_trace_token_from_query_text(self) -> None:
        documents = [
            {
                "application_name": None,
                "plan": {
                    "Query Text": "SET citracer.trace_id='trace-a'; SELECT count(*) FROM t",
                    "Plan": {"Node Type": "Aggregate"},
                },
            },
            {
                "application_name": None,
                "plan": {
                    "Query Text": "SELECT count(*) FROM unrelated",
                    "Plan": {"Node Type": "Aggregate"},
                },
            },
        ]

        selected = select_documents(
            documents, mode="regional", trace_tokens=("trace-a",)
        )

        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["correlation_method"], "query_text_trace_token")

    def test_auto_explain_preserves_citus_remote_plan_text(self) -> None:
        log = """
[epoch=100.500] [123] [app=trace-a-eu] LOG:  duration: 12.500 ms  plan:
{
  "Plan": {
    "Node Type": "Custom Scan",
    "Distributed Query": {
      "Job": {
        "Tasks": [{
          "Remote Plan": [
            Aggregate (actual rows=1 loops=1)
              ->  Index Only Scan using events_tenant_idx
          ]
        }]
      }
    }
  }
}
""".strip()

        documents = extract_auto_explain_documents(log)

        remote_plan = documents[0]["plan"]["Plan"]["Distributed Query"]["Job"][
            "Tasks"
        ][0]["Remote Plan"]
        self.assertEqual(
            remote_plan,
            [
                "Aggregate (actual rows=1 loops=1)",
                "->  Index Only Scan using events_tenant_idx",
            ],
        )

    def test_runtime_returns_structured_plans_without_raw_log_by_default(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            postgres_log = root / "postgres.log"
            postgres_log.write_text("baseline\n", encoding="utf-8")
            config = NodeAgentConfig(
                node_id="eu-coord-1",
                logical_region="eu",
                node_role="regional",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"clock", "postgres_auto_explain"}),
                postgres_log_sources=(("postgres", postgres_log),),
            )
            runtime = CaptureRuntime(config)
            request = parse_capture_request(
                {
                    "capture_id": "capture-a",
                    "trace_tokens": ["trace-a"],
                    "collectors": [
                        {"name": "clock"},
                        {
                            "name": "postgres_auto_explain",
                            "options": {"source": "postgres", "mode": "regional"},
                        },
                    ],
                },
                max_ttl_seconds=config.max_capture_seconds,
            )
            runtime.start(request)
            with postgres_log.open("a", encoding="utf-8") as handle:
                handle.write(
                    "[epoch=200.0] [88] [app=trace-a-eu] LOG:  duration: 2.0 ms  plan:\n"
                    '{"Query Text":"SELECT 1","Plan":{"Node Type":"Result"}}\n'
                )
            status = runtime.stop("capture-a")
            runtime.close()

            paths = {item["relative_path"] for item in status["artifacts"]}
            self.assertIn("auto-explain-postgres.json", paths)
            self.assertNotIn("postgres-log-postgres.log", paths)
            payload = json.loads((root / "spool/capture-a/auto-explain-postgres.json").read_text())
            self.assertEqual(payload["selected_document_count"], 1)

    def test_runtime_rejects_new_capture_when_agent_spool_budget_is_exhausted(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            spool = root / "spool"
            spool.mkdir()
            (spool / "retained-capture.bin").write_bytes(b"x" * 70)
            config = NodeAgentConfig(
                node_id="gac-1",
                logical_region="global",
                node_role="gac",
                spool_dir=spool,
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
                max_archive_bytes=40,
                max_spool_bytes=100,
            )
            runtime = CaptureRuntime(config)
            request = parse_capture_request(
                {
                    "capture_id": "capture-a",
                    "collectors": [{"name": "clock"}],
                },
                max_ttl_seconds=config.max_capture_seconds,
            )
            try:
                with self.assertRaisesRegex(ValueError, "spool budget exhausted"):
                    runtime.start(request)
                self.assertEqual(runtime.health()["spool"]["usage_bytes"], 70)
            finally:
                runtime.close()

    def test_runtime_reaps_and_prunes_expired_abandoned_captures(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = NodeAgentConfig(
                node_id="gac-1",
                logical_region="global",
                node_role="gac",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
                terminal_capture_retention_seconds=0.05,
            )
            runtime = CaptureRuntime(config)
            try:
                request = parse_capture_request(
                    {
                        "capture_id": "capture-ephemeral",
                        "collectors": [{"name": "clock"}],
                        "ttl_seconds": 1.0,
                    },
                    max_ttl_seconds=config.max_capture_seconds,
                )
                runtime.start(request)
                runtime.stop("capture-ephemeral")
                time.sleep(0.08)
                pruned = runtime.prune_spool()
                self.assertIn("capture-ephemeral", pruned["evicted_capture_ids"])
                self.assertFalse((root / "spool" / "capture-ephemeral").exists())
            finally:
                runtime.close()

    def test_hook_collector_rejects_capture_while_extension_spool_guard_is_active(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(
                hook_spool,
                enqueued=0,
                persisted=0,
                spool_guard_active=True,
            )
            config = NodeAgentConfig(
                node_id="gac-1",
                logical_region="global",
                node_role="gac",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )

            with self.assertRaisesRegex(ValueError, "spool guard is active"):
                PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                    ),
                    {"mode": "gac", "activation": "session_trace"},
                )

    def test_consuming_hook_capture_removes_batches_before_its_boundary(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            prior = hook_spool / "citracer-batch-prior.jsonl"
            prior.write_text(json.dumps(hook_event(1, 10)) + "\n", encoding="utf-8")
            write_queue_status(hook_spool, enqueued=1, persisted=1)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                allow_broad_capture_windows=True,
            )

            running = PostgresHookEventCollector().start(
                CollectorContext(config, "capture-a", ("capture-a",), capture_dir),
                {
                    "mode": "worker",
                    "consume": True,
                    "activation": "observe",
                    "flush_wait_seconds": 0,
                },
            )
            current = hook_spool / "citracer-batch-current.jsonl"
            current.write_text(json.dumps(hook_event(2, 20)) + "\n", encoding="utf-8")
            running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertFalse(prior.exists())
            self.assertFalse(current.exists())
            self.assertEqual(payload["pre_start_cleanup"]["removed"], [prior.name])
            self.assertEqual(payload["selected_document_count"], 1)

    def test_spool_guard_wait_observes_extension_recovery_after_cleanup(self) -> None:
        with TemporaryDirectory() as temporary:
            source = Path(temporary)
            with patch(
                "citracer.agent.collectors.read_hook_queue_status",
                side_effect=[
                    {"spool_guard_active": True},
                    {"spool_guard_active": False},
                ],
            ):
                status = wait_for_hook_spool_guard_clear(source, timeout_seconds=0.1)
            self.assertEqual(status, {"spool_guard_active": False})

    def test_prior_hook_batch_cleanup_reports_bytes(self) -> None:
        with TemporaryDirectory() as temporary:
            source = Path(temporary)
            batch = source / "citracer-batch-prior.jsonl"
            batch.write_bytes(b"abc")
            result = remove_prior_hook_batches(source, frozenset({batch.name}))
            self.assertEqual(result["removed"], [batch.name])
            self.assertEqual(result["removed_size_bytes"], 3)
            self.assertEqual(result["errors"], [])

    def test_hook_collector_reads_only_new_complete_events(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            existing = hook_spool / "citracer-existing.json"
            existing.write_text(json.dumps(hook_event(1, 10)), encoding="utf-8")
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                allow_broad_capture_windows=True,
            )
            running = PostgresHookEventCollector().start(
                CollectorContext(config, "capture-a", (), capture_dir),
                {"mode": "worker", "flush_wait_seconds": 0},
            )
            new_event = hook_spool / "citracer-new.json"
            new_event.write_text(json.dumps(hook_event(2, 20)), encoding="utf-8")

            artifacts = running.stop()

            self.assertEqual(len(artifacts), 1)
            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["candidate_file_count"], 1)
            self.assertEqual(payload["selected_document_count"], 1)
            self.assertEqual(payload["documents"][0]["global_pid"], 20)
            self.assertTrue(existing.exists())
            self.assertTrue(new_event.exists())

    def test_window_baseline_is_recorded_before_window_activation(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=0, persisted=0)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                allow_broad_capture_windows=True,
            )

            def activate(window: PostgresCaptureWindow) -> dict[str, object]:
                event = {
                    **hook_event(2, 20),
                    "trace_id": None,
                    "capture_window_id": "capture-a",
                }
                (hook_spool / "citracer-batch-fast.jsonl").write_text(
                    json.dumps(event) + "\n", encoding="utf-8"
                )
                window.started = {"status": "started"}
                return window.started

            with (
                patch.object(
                    PostgresCaptureWindow,
                    "start",
                    autospec=True,
                    side_effect=activate,
                ),
                patch.object(
                    PostgresCaptureWindow,
                    "stop",
                    autospec=True,
                    return_value={"status": "stopped"},
                ),
            ):
                running = PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                    ),
                    {
                        "mode": "worker",
                        "database": "app",
                        "activation": "window_citus",
                        "flush_wait_seconds": 0,
                    },
                )
                running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["candidate_batch_count"], 1)
            self.assertEqual(payload["selected_document_count"], 1)

    def test_unrelated_window_events_do_not_consume_selected_output_limit(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=0, persisted=0)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
                allow_broad_capture_windows=True,
                max_archive_bytes=1200,
            )
            with (
                patch.object(
                    PostgresCaptureWindow,
                    "start",
                    autospec=True,
                    return_value={"status": "started"},
                ),
                patch.object(
                    PostgresCaptureWindow,
                    "stop",
                    autospec=True,
                    return_value={"status": "stopped"},
                ),
            ):
                running = PostgresHookEventCollector().start(
                    CollectorContext(
                        config,
                        "capture-a",
                        ("capture-a",),
                        capture_dir,
                    ),
                    {
                        "mode": "worker",
                        "database": "app",
                        "activation": "window_citus",
                        "flush_wait_seconds": 0,
                    },
                )
                unrelated = {
                    **hook_event(2, 20),
                    "plan": {
                        "Plan": {"Node Type": "Result"},
                        "Query Text": "SELECT '" + "x" * 5000 + "'",
                    },
                }
                selected = {
                    **hook_event(3, 30),
                    "trace_id": None,
                    "capture_window_id": "capture-a",
                }
                (hook_spool / "citracer-batch-mixed.jsonl").write_text(
                    json.dumps(unrelated) + "\n" + json.dumps(selected) + "\n",
                    encoding="utf-8",
                )
                running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertGreater(payload["inspected_size_bytes"], config.max_archive_bytes)
            self.assertLess(payload["selected_size_bytes"], config.max_archive_bytes)
            self.assertEqual(payload["selected_document_count"], 1)
            self.assertEqual(
                payload["event_classification"],
                {
                    "observed_in_window": 2,
                    "parsed_valid": 2,
                    "accepted_by_node_filter": 1,
                    "rejected_as_foreign": 1,
                    "invalid_record_count": 0,
                    "parse_error_count": 0,
                    "invariant_satisfied": True,
                },
            )

    def test_hook_collector_consumes_valid_mixed_batch_after_classification(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=0, persisted=0)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                allowed_databases=("app",),
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )
            with (
                patch.object(
                    PostgresCaptureWindow,
                    "start",
                    autospec=True,
                    return_value={"status": "started"},
                ),
                patch.object(
                    PostgresCaptureWindow,
                    "stop",
                    autospec=True,
                    return_value={"status": "stopped"},
                ),
            ):
                running = PostgresHookEventCollector().start(
                    CollectorContext(config, "capture-a", ("capture-a",), capture_dir),
                    {
                        "mode": "worker",
                        "database": "app",
                        "activation": "window_citus",
                        "consume": True,
                        "flush_wait_seconds": 0,
                    },
                )
                selected = {
                    **hook_event(2, 20),
                    "capture_window_id": "capture-a",
                }
                foreign = {
                    **hook_event(3, 30),
                    "capture_window_id": "another-capture",
                }
                batch = hook_spool / "citracer-batch-mixed.jsonl"
                batch.write_text(
                    json.dumps(selected) + "\n" + json.dumps(foreign) + "\n",
                    encoding="utf-8",
                )

                running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["selected_document_count"], 1)
            self.assertEqual(payload["event_classification"]["rejected_as_foreign"], 1)
            self.assertEqual(payload["cleanup"]["removed"], [batch.name])
            self.assertEqual(payload["cleanup"]["retained_invalid"], [])
            self.assertFalse(batch.exists())

    def test_hook_collector_reads_atomic_batches_and_reports_queue_loss(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=10, persisted=10)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )
            running = PostgresHookEventCollector().start(
                CollectorContext(config, "capture-a", (), capture_dir),
                {"mode": "worker", "consume": True, "flush_wait_seconds": 0},
            )
            batch = hook_spool / "citracer-batch-1-1-1.jsonl"
            batch.write_text(
                "\n".join(json.dumps(hook_event(pid, 20)) for pid in (2, 3)) + "\n",
                encoding="utf-8",
            )
            write_queue_status(
                hook_spool,
                enqueued=12,
                persisted=12,
                batches_written=1,
                dropped_full=1,
            )

            running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["candidate_file_count"], 0)
            self.assertEqual(payload["candidate_batch_count"], 1)
            self.assertEqual(payload["selected_document_count"], 2)
            self.assertEqual(payload["queue_status_delta"]["enqueued"], 2)
            self.assertEqual(payload["queue_status_delta"]["persisted"], 2)
            self.assertEqual(payload["queue_status_delta"]["dropped_full"], 1)
            self.assertTrue(payload["queue_status_delta"]["loss_observed"])
            self.assertEqual(payload["transport_loss"]["queue_drops"], 1)
            self.assertEqual(payload["transport_loss"]["oversized_plan_drops"], 0)
            self.assertEqual(payload["transport_loss"]["status"], "loss_observed")
            self.assertEqual(payload["cleanup"]["removed"], [batch.name])
            self.assertEqual(payload["cleanup"]["errors"], [])
            self.assertFalse(batch.exists())

    def test_exact_capture_reports_scope_peak_and_lifecycle_evidence(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=10, persisted=10)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )
            with (
                patch.object(
                    PostgresCaptureWindow,
                    "start",
                    autospec=True,
                    return_value={"active": True, "peak_queue_depth": 0},
                ),
                patch.object(
                    PostgresCaptureWindow,
                    "stop",
                    autospec=True,
                    return_value={
                        "active": False,
                        "changed": True,
                        "budget_exhausted": False,
                        "peak_queue_depth": 7,
                    },
                ),
            ):
                running = PostgresHookEventCollector().start(
                    CollectorContext(config, "trace-a", ("trace-a",), capture_dir),
                    {
                        "mode": "worker",
                        "activation": "propagated_trace",
                        "consume": True,
                        "flush_wait_seconds": 0,
                    },
                )
                batch = hook_spool / "citracer-batch-lifecycle.jsonl"
                batch.write_text(
                    json.dumps(
                        {
                            **lifecycle_event(22, "aborted"),
                            "trace_id": "trace-a",
                            "capture_mode": "exact_propagated",
                            "capture_window_id": "trace-a",
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                )
                write_queue_status(hook_spool, enqueued=11, persisted=11)
                running.stop()

            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["selected_lifecycle_event_count"], 1)
            self.assertEqual(payload["lifecycle_events"][0]["status"], "aborted")
            self.assertEqual(payload["queue_pressure"]["peak_slot_depth"], 7)
            self.assertEqual(payload["queue_pressure"]["slot_capacity"], 64)
            self.assertAlmostEqual(
                payload["queue_pressure"]["peak_capacity_ratio"], 7 / 64
            )

    def test_hook_collector_reports_cleanup_failure_without_losing_artifact(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=0, persisted=0)
            config = NodeAgentConfig(
                node_id="eu-worker-1",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )
            running = PostgresHookEventCollector().start(
                CollectorContext(config, "capture-a", (), capture_dir),
                {"mode": "worker", "consume": True, "flush_wait_seconds": 0},
            )
            batch = hook_spool / "citracer-batch-1-1-1.jsonl"
            batch.write_text(json.dumps(hook_event(2, 20)) + "\n", encoding="utf-8")

            with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
                artifacts = running.stop()

            self.assertEqual(len(artifacts), 1)
            payload = json.loads((capture_dir / "postgres-hook-events.json").read_text())
            self.assertEqual(payload["selected_document_count"], 1)
            self.assertEqual(payload["cleanup"]["removed"], [])
            self.assertEqual(payload["cleanup"]["errors"][0]["file"], batch.name)
            self.assertTrue(batch.exists())

    def test_hook_and_auto_explain_plan_comparison_ignores_document_wrappers(self) -> None:
        plan = {
            "Query Text": "SELECT count(*) FROM events",
            "Plan": {
                "Node Type": "Aggregate",
                "Actual Rows": 1,
                "Actual Loops": 1,
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "events_123",
                        "Actual Rows": 200,
                        "Actual Loops": 1,
                        "Shared Hit Blocks": 20,
                    }
                ],
            },
        }
        hook = {"plan": plan, "capture_source": "postgres_executor_hook"}
        auto = {"plan": {**plan, "Execution Time": 8.2}, "capture_source": "auto_explain"}

        comparison = compare_plan_documents(hook, auto)

        self.assertTrue(comparison["structural_match"])
        self.assertTrue(comparison["direct_metrics_match"])
        self.assertEqual(comparison["operator_count"], 2)

    def test_hook_event_classifies_nested_task_and_citus_control_wrapper(self) -> None:
        nested = hook_event(2, 20)
        nested["nesting_level"] = 1
        self.assertEqual(hook_event_document(nested)["capture_role"], "task_plan")

        wrapper = hook_event(2, 20)
        wrapper["plan"]["Plan"] = {
            "Node Type": "Function Scan",
            "Function Name": "worker_save_query_explain_analyze",
        }
        self.assertEqual(hook_event_document(wrapper)["capture_role"], "citus_control")

        transfer = hook_event(2, 20)
        transfer["nesting_level"] = 2
        transfer["plan"]["Plan"] = {
            "Node Type": "Function Scan",
            "Function Name": "fetch_intermediate_results",
        }
        self.assertEqual(hook_event_document(transfer)["capture_role"], "citus_transfer")

    def test_repartition_requires_one_unique_substantive_worker_lineage(self) -> None:
        regional = {
            "plan": {
                "Plan": {
                    "Node Type": "Custom Scan",
                    "Distributed Query": {
                        "Job": {
                            "Dependent Jobs": [{"Map Task Count": 64}],
                            "Tasks Shown": "None, not supported for re-partition queries",
                        }
                    },
                }
            }
        }
        useful = {
            "capture_role": "task_plan",
            "plan": {
                "Query Text": "SELECT * FROM events_102008",
                "Plan": {"Node Type": "Seq Scan", "Relation Name": "events_102008"},
            },
        }
        control = {
            "capture_role": "task_plan",
            "plan": {
                "Query Text": "SELECT gid FROM pg_prepared_xacts",
                "Plan": {"Node Type": "Nested Loop", "Schema": "pg_catalog"},
            },
        }
        gpids, method = infer_regional_global_pids(
            regional,
            [],
            "eu",
            {
                ("eu", 101): [({"logical_region": "eu"}, useful)],
                ("eu", 202): [({"logical_region": "eu"}, control)],
            },
        )

        self.assertEqual(gpids, [101])
        self.assertEqual(method, "unique_substantive_repartition_worker_lineage")

    def test_repartition_rejects_two_concurrent_substantive_worker_lineages(self) -> None:
        regional = {
            "plan": {
                "Plan": {
                    "Node Type": "Custom Scan",
                    "Distributed Query": {
                        "Job": {
                            "Dependent Jobs": [{"Map Task Count": 64}],
                            "Tasks Shown": "None, not supported for re-partition queries",
                        }
                    },
                }
            }
        }
        worker = {
            "capture_role": "task_plan",
            "plan": {
                "Query Text": "SELECT * FROM events_102008",
                "Plan": {"Node Type": "Seq Scan", "Relation Name": "events_102008"},
            },
        }

        with self.assertRaisesRegex(ValueError, "unique substantive worker lineage"):
            infer_regional_global_pids(
                regional,
                [],
                "eu",
                {
                    ("eu", 101): [({"logical_region": "eu"}, worker)],
                    ("eu", 202): [({"logical_region": "eu"}, worker)],
                },
            )

    def test_sampled_global_pid_resolves_identical_task_sql_candidates(self) -> None:
        regional = {
            "plan": {
                "Plan": {
                    "Node Type": "Custom Scan",
                    "Distributed Query": {
                        "Job": {"Tasks": [{"Query": "SELECT 1"}]}
                    },
                }
            }
        }
        source_hash = hashlib.sha256(b"SELECT 1").hexdigest()
        worker = {
            "capture_role": "task_plan",
            "source_text_sha256": source_hash,
            "plan": {"Plan": {"Node Type": "Result"}},
        }

        gpids, method = infer_regional_global_pids(
            regional,
            [],
            "eu",
            {
                ("eu", 1001): [({"logical_region": "eu"}, worker)],
                ("eu", 1002): [({"logical_region": "eu"}, worker)],
            },
            preferred_global_pid=1002,
            preferred_method="sampled_citus_stat_activity",
        )

        self.assertEqual(gpids, [1002])
        self.assertEqual(method, "sampled_citus_stat_activity")

    def test_direct_citus_global_pid_is_typed_and_conflicts_fail_closed(self) -> None:
        document = {
            "global_pid": 9001,
            "global_pid_source": "pg_catalog.citus_backend_gpid",
            "citus_backend_global_pid": 9001,
            "global_pid_consistent": True,
        }
        self.assertEqual(direct_citus_global_pid(document), 9001)
        require_consistent_direct_global_pid(
            document, node={"node_id": "eu-coord-1"}
        )

        document["global_pid_consistent"] = False
        document["citus_backend_global_pid"] = 9002
        with self.assertRaisesRegex(ValueError, "conflicting Citus global PID"):
            require_consistent_direct_global_pid(
                document, node={"node_id": "eu-coord-1"}
            )

    def test_exact_planned_task_hash_retains_unclassified_worker_statement(self) -> None:
        task_sql = "SELECT count(*) FROM public.reference_table"
        regional = {
            "region": "eu",
            "global_pid": "9001",
            "global_pids": ["9001"],
            "plan": {
                "Plan": {
                    "Node Type": "Custom Scan",
                    "Distributed Query": {
                        "Job": {"Tasks": [{"Query": task_sql}]}
                    },
                }
            },
        }
        expected = planned_task_hashes_by_lineage([regional])
        document = {
            "capture_role": "execution_statement",
            "global_pid": 9001,
            "correlation_text_sha256": correlation_sql_hash(task_sql),
        }

        self.assertTrue(
            worker_document_is_task_evidence(
                {"logical_region": "eu"}, document, expected
            )
        )
        document["correlation_text_sha256"] = correlation_sql_hash("SELECT 1")
        self.assertFalse(
            worker_document_is_task_evidence(
                {"logical_region": "eu"}, document, expected
            )
        )

    def test_hook_event_decodes_v2_explain_payload(self) -> None:
        event = hook_event(2, 20)
        plan = event.pop("plan")
        event.update(
            {
                "schema_version": 2,
                "plan_format": "postgres_explain_json",
                "plan_payload": json.dumps(plan),
            }
        )

        document = hook_event_document(event)

        self.assertEqual(document["plan"]["Plan"]["Node Type"], "Result")
        self.assertEqual(document["database_oid"], 1)
        self.assertEqual(document["user_oid"], 10)
        self.assertEqual(document["backend_started_at_unix"], 90.000002)
        self.assertIsNone(document["compatibility_adapter"])

    def test_hook_event_preserves_fdw_cursor_identity_without_query_text(self) -> None:
        event = hook_event(2, 20)
        event["statement_kind"] = "fdw_cursor"
        event["fdw_cursor_number"] = 2
        event["backend_statement_sequence"] = 17
        event["parent_backend_statement_sequence"] = None
        event["plan"] = {"Plan": {"Node Type": "Custom Scan"}}

        document = hook_event_document(event)

        self.assertEqual(document["fdw_cursor_number"], 2)
        self.assertEqual(document["backend_statement_sequence"], 17)
        self.assertNotIn("Query Text", document["plan"])

    def test_hook_event_preserves_direct_citus_backend_identity(self) -> None:
        event = hook_event(2, 20)
        event.update(
            {
                "schema_version": 7,
                "global_pid_source": "pg_catalog.citus_backend_gpid",
                "citus_backend_global_pid": 20,
                "global_pid_consistent": True,
            }
        )

        document = hook_event_document(event)

        self.assertEqual(document["citus_backend_global_pid"], 20)
        self.assertEqual(
            document["global_pid_source"], "pg_catalog.citus_backend_gpid"
        )
        self.assertTrue(document["global_pid_consistent"])

    def test_hook_event_preserves_target_backend_effective_settings(self) -> None:
        event = hook_event(2, 20)
        event.update(
            {
                "schema_version": 3,
                "settings_snapshot_id": "sha256:settings",
                "effective_settings": {
                    "work_mem": {"value": "256MB", "source": "session"},
                    "track_io_timing": {"value": "on", "source": "configuration file"},
                },
            }
        )

        document = hook_event_document(event)

        self.assertEqual(document["settings_snapshot_id"], "sha256:settings")
        self.assertEqual(
            document["effective_settings"]["work_mem"]["value"], "256MB"
        )

    def test_hook_event_preserves_query_scoped_tcp_observation(self) -> None:
        event = hook_event(2, 20)
        event["network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "measurement_kind": "observed",
            "byte_semantics": (
                "tcp_application_stream_bytes_including_postgresql_protocol_and_"
                "tls_framing_excluding_ip_tcp_headers"
            ),
            "attribution": (
                "gac_query_socket_totals_with_postgres_fdw_branch_fetch_deltas"
            ),
            "availability": "observed",
            "reason_code": None,
            "coverage": {"status": "complete"},
            "total_bytes_received": 1048576,
            "total_bytes_acked": 4096,
            "endpoints": [
                {
                    "socket_cookie": 99,
                    "local_address": "10.0.0.1",
                    "local_port": 44000,
                    "remote_address": "10.0.0.10",
                    "remote_port": 5432,
                    "opened_during_query": False,
                    "bytes_received": 1048576,
                    "bytes_acked": 4096,
                }
            ],
            "fdw_branches": [],
            "reconciliation": {
                "branch_bytes_received": 0,
                "unattributed_bytes_received": 1048576,
                "branch_overage_bytes_received": 0,
            },
        }

        document = hook_event_document(event)

        self.assertEqual(
            document["network_observation"]["total_bytes_received"], 1048576
        )
        self.assertEqual(
            document["network_observation"]["endpoints"][0]["remote_port"],
            5432,
        )

    def test_metadata_queries_cover_context_and_citus_topology(self) -> None:
        metadata = metadata_sql()
        topology = citus_topology_sql()

        self.assertIn("pg_settings", metadata)
        self.assertIn("pg_foreign_server", metadata)
        self.assertIn("pg_user_mappings", metadata)
        self.assertNotIn("FROM pg_user_mapping m", metadata)
        self.assertIn("[REDACTED]", metadata)
        self.assertIn("WHERE TRUE", metadata)
        worker_metadata = metadata_sql("worker")
        self.assertIn("FROM pg_settings", worker_metadata)
        self.assertIn("WHERE TRUE", worker_metadata)
        self.assertNotIn("name = ANY", worker_metadata)
        for catalog in (
            "pg_dist_node",
            "pg_dist_local_group",
            "pg_dist_partition",
            "pg_dist_shard",
            "pg_dist_placement",
            "pg_dist_colocation",
        ):
            self.assertIn(catalog, topology)

    def test_hook_event_preserves_citus_remote_plan_text(self) -> None:
        event = hook_event(2, 20)
        event.pop("plan")
        event.update(
            {
                "schema_version": 2,
                "plan_format": "postgres_explain_json",
                "plan_payload": """{
    "Plan": {
      "Node Type": "Custom Scan",
      "Custom Plan Provider": "Citus Adaptive",
      "Distributed Query": {
        "Job": {
          "Tasks": [
            {
              "Task Number": 0,
              "Remote Plan": [
                Aggregate (actual rows=1 loops=1)
                  ->  Index Only Scan using events_tenant_idx
              ]
            }
          ]
        }
      }
    }
}""",
            }
        )

        plan, adapter = decode_hook_event_plan(event)

        task = plan["Plan"]["Distributed Query"]["Job"]["Tasks"][0]
        self.assertEqual(adapter, "citus_remote_plan_text_v1")
        self.assertEqual(
            task["Remote Plan"],
            [
                "Aggregate (actual rows=1 loops=1)",
                "->  Index Only Scan using events_tenant_idx",
            ],
        )


class AgentRuntimeRecoveryTest(unittest.TestCase):
    def test_recovery_selects_only_exact_capture_members_from_hook_spool(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            hook_spool = root / "hook-spool"
            capture_dir = root / "capture-a"
            hook_spool.mkdir()
            capture_dir.mkdir()
            write_queue_status(hook_spool, enqueued=2, persisted=2)
            status = json.loads(
                (hook_spool / "citracer-status.json").read_text(encoding="utf-8")
            )
            status["sampled_at_unix"] = time.time() + 10
            (hook_spool / "citracer-status.json").write_text(
                json.dumps(status), encoding="utf-8"
            )
            matching = {
                **hook_event(2, 20),
                "trace_id": None,
                "capture_window_id": "capture-a",
            }
            unrelated = {
                **hook_event(3, 30),
                "trace_id": None,
                "capture_window_id": "capture-b",
            }
            (hook_spool / "citracer-batch-recovery.jsonl").write_text(
                json.dumps(matching) + "\n" + json.dumps(unrelated) + "\n",
                encoding="utf-8",
            )
            config = NodeAgentConfig(
                node_id="node-a",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"postgres_hook_events"}),
                postgres_hook_spool_dir=hook_spool,
            )

            recover_hook_events(
                config,
                "capture-a",
                capture_dir,
                {"status": "stopped"},
            )

            payload = json.loads(
                (capture_dir / "postgres-hook-events.json").read_text(encoding="utf-8")
            )
            self.assertTrue(payload["recovered_after_agent_restart"])
            self.assertEqual(payload["selected_document_count"], 1)
            self.assertEqual(payload["documents"][0]["global_pid"], 20)
            self.assertEqual(
                payload["inspected_size_bytes"],
                (hook_spool / "citracer-batch-recovery.jsonl").stat().st_size,
            )
            self.assertGreater(payload["selected_size_bytes"], 0)

    def test_restart_preserves_files_and_aborts_interrupted_capture(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture_dir = root / "spool" / "capture-a"
            capture_dir.mkdir(parents=True)
            (capture_dir / "clock.json").write_text("{}\n", encoding="utf-8")
            (capture_dir / "capture-manifest.json").write_text(
                json.dumps(
                    {
                        "capture_id": "capture-a",
                        "trace_tokens": ["trace-a"],
                        "status": "active",
                        "started_at_unix": 100.0,
                        "collector_names": ["clock"],
                        "artifacts": [],
                    }
                ),
                encoding="utf-8",
            )
            config = NodeAgentConfig(
                node_id="node-a",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
            )

            runtime = CaptureRuntime(config)
            try:
                status = runtime.status("capture-a")
                archive = runtime.archive("capture-a")
            finally:
                runtime.close()

            self.assertEqual(status["status"], "aborted")
            self.assertIn("agent_restart_recovered_active_capture", status["error"])
            self.assertEqual(
                [item["relative_path"] for item in status["artifacts"]],
                ["clock.json"],
            )
            self.assertTrue(archive.is_file())


class AgentHTTPTest(unittest.TestCase):
    def test_authenticated_capture_lifecycle_and_archive(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = NodeAgentConfig(
                node_id="node-a",
                logical_region="eu",
                node_role="worker",
                spool_dir=root / "spool",
                bind_host="127.0.0.1",
                port=0,
                auth_required=True,
                enabled_collectors=frozenset({"clock"}),
            )
            runtime = CaptureRuntime(config)
            server = AgentHTTPServer(runtime, "secret-token")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = int(server.server_address[1])
            client = NodeAgentClient(
                NodeEndpoint("node-a", f"http://127.0.0.1:{port}", "secret-token")
            )
            unauthenticated = NodeAgentClient(NodeEndpoint("node-a", f"http://127.0.0.1:{port}"))
            try:
                self.assertEqual(client.health()["status"], "ok")
                clock = client.clock()
                self.assertEqual(clock["schema_version"], "citracer-clock-probe-v1")
                self.assertLessEqual(
                    clock["request_received_at_unix"],
                    clock["response_generated_at_unix"],
                )
                self.assertEqual(
                    client.hardware_inventory()["schema_version"],
                    HARDWARE_INVENTORY_SCHEMA,
                )
                with self.assertRaises(RuntimeError):
                    unauthenticated.health()
                with self.assertRaises(RuntimeError):
                    unauthenticated.clock()
                started = client.start(
                    {
                        "capture_id": "capture-http",
                        "trace_tokens": [],
                        "collectors": [{"name": "clock"}],
                        "ttl_seconds": 30,
                    }
                )
                self.assertEqual(started["status"], "active")
                time.sleep(0.01)
                stopped = client.stop("capture-http")
                self.assertEqual(stopped["status"], "complete")
                archive = client.archive("capture-http")
                output = root / "download"
                output.mkdir()
                safe_extract_tar_gz(archive, output)
                self.assertTrue((output / "capture-http/capture-manifest.json").is_file())
                deleted = client.delete("capture-http")
                self.assertEqual(deleted["status"], "deleted")
                self.assertFalse((root / "spool/capture-http").exists())
                self.assertFalse((root / "spool/capture-http.tar.gz").exists())
            finally:
                server.shutdown()
                server.server_close()
                runtime.close()
                thread.join(timeout=2)


class DistributedCoordinatorTest(unittest.TestCase):
    def test_clock_calibration_excludes_remote_processing_time(self) -> None:
        class FakeClient:
            def clock(self) -> dict[str, object]:
                return {
                    "request_received_at_unix": 100.010,
                    "response_generated_at_unix": 100.012,
                }

        coordinator = DistributedCaptureCoordinator(
            [NodeEndpoint("node-a", "http://node-a")]
        )
        coordinator.clients = {"node-a": FakeClient()}

        with patch(
            "citracer.agent.client.time.time",
            side_effect=[100.0, 100.022],
        ):
            result = coordinator.calibrate_clocks(samples=1)["node-a"]

        self.assertEqual(result["status"], "available")
        self.assertAlmostEqual(result["server_processing_ms"], 2.0, places=5)
        self.assertAlmostEqual(result["network_round_trip_ms"], 20.0, places=5)
        self.assertAlmostEqual(result["remote_minus_controller_ms"], 0.0, places=5)
        self.assertAlmostEqual(result["uncertainty_ms"], 10.0, places=5)

    def test_partial_archive_failure_preserves_successful_node_artifacts(self) -> None:
        class FakeClient:
            def __init__(self, node_id: str, archive: bytes | None) -> None:
                self.node_id = node_id
                self.archive_body = archive
                self.deleted = False

            def stop(self, capture_id: str) -> dict:
                return {
                    "capture_id": capture_id,
                    "status": "complete",
                    "node": {"node_id": self.node_id},
                }

            def archive(self, _capture_id: str) -> bytes:
                if self.archive_body is None:
                    raise RuntimeError("node unavailable")
                return self.archive_body

            def delete(self, _capture_id: str) -> dict:
                self.deleted = True
                return {"status": "deleted"}

        body = io.BytesIO()
        with tarfile.open(fileobj=body, mode="w:gz") as archive:
            payload = b"{}\n"
            info = tarfile.TarInfo("capture-a/clock.json")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        coordinator = DistributedCaptureCoordinator(
            [
                NodeEndpoint("node-a", "http://node-a"),
                NodeEndpoint("node-b", "http://node-b"),
            ]
        )
        coordinator.clients = {
            "node-a": FakeClient("node-a", body.getvalue()),
            "node-b": FakeClient("node-b", None),
        }

        with TemporaryDirectory() as temporary:
            manifest = coordinator.stop_and_collect(
                {"node-a": "capture-a", "node-b": "capture-b"},
                Path(temporary),
            )

            self.assertFalse(manifest["complete"])
            self.assertEqual(manifest["collected_node_count"], 1)
            self.assertIn("node-a", manifest["nodes"])
            self.assertEqual(manifest["failures"]["node-b"]["stage"], "archive")
            self.assertEqual(
                manifest["failures"]["node-b"]["remote_cleanup"]["status"],
                "retained_after_archive_failure",
            )
            self.assertTrue(coordinator.clients["node-a"].deleted)
            self.assertFalse(coordinator.clients["node-b"].deleted)
            self.assertTrue(
                (Path(temporary) / "node-a/capture-a/clock.json").is_file()
            )

    def test_resumes_verified_nodes_after_interrupt_and_rejects_a_changed_checkpoint(self) -> None:
        from unittest.mock import Mock

        endpoints = [NodeEndpoint(node, f"http://{node}") for node in ("a", "b")]
        ids = {ep.node_id: f"run-{ep.node_id}" for ep in endpoints}
        clients = {}
        for node, capture_id in ids.items():
            body = io.BytesIO()
            with tarfile.open(fileobj=body, mode="w:gz") as archive:
                payload = node.encode()
                member = tarfile.TarInfo(f"{capture_id}/clock.json")
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))
            clients[node] = Mock()
            clients[node].stop.return_value = {
                "node": {"node_id": node}, "capture_id": capture_id, "status": "complete",
                "artifacts": [{"relative_path": "clock.json", "sha256": hashlib.sha256(payload).hexdigest()}],
            }
            clients[node].archive.return_value = body.getvalue()
            clients[node].delete.return_value = {"status": "deleted"}

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = DistributedCaptureCoordinator(endpoints)
            first.clients = clients
            clients["b"].archive.side_effect = ConnectionError("interrupted")
            partial = first.stop_and_collect(ids, root, retain_archives=False)
            self.assertFalse(partial["complete"])
            clients["b"].delete.assert_not_called()
            # A fresh coordinator must also recover when the final manifest was never published.
            (root / "distributed-capture.json").unlink()
            second = DistributedCaptureCoordinator(endpoints)
            second.clients = clients
            clients["b"].archive.side_effect = None
            complete = second.stop_and_collect(ids, root, retain_archives=False)
            self.assertTrue(complete["complete"])
            clients["a"].stop.assert_called_once()
            clients["a"].archive.assert_called_once()
            clients["a"].delete.assert_called_once()
            clients["b"].delete.assert_called_once()
            with self.assertRaisesRegex(ValueError, "capture IDs differ"):
                second.stop_and_collect({**ids, "b": "another-run"}, root, retain_archives=False)
            (root / "a/run-a/clock.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "checkpoint files changed"):
                second.stop_and_collect(ids, root, retain_archives=False)

    def test_bad_artifact_digest_retains_remote_and_can_be_retrieved_again(self) -> None:
        from unittest.mock import Mock

        client = Mock()
        coordinator = DistributedCaptureCoordinator([NodeEndpoint("a", "http://a")])
        coordinator.clients = {"a": client}
        body = io.BytesIO()
        with tarfile.open(fileobj=body, mode="w:gz") as archive:
            member = tarfile.TarInfo("id/clock.json")
            member.size = 2
            archive.addfile(member, io.BytesIO(b"ok"))
        client.archive.return_value = body.getvalue()
        artifact = {"relative_path": "clock.json", "sha256": "wrong"}
        client.stop.return_value = {"node": {"node_id": "a"}, "capture_id": "id",
                                    "status": "complete", "artifacts": [artifact]}
        client.delete.return_value = {"status": "deleted"}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = coordinator.stop_and_collect({"a": "id"}, root)
            self.assertEqual(first["failures"]["a"]["stage"], "verify")
            self.assertFalse((root / "a").exists())
            client.delete.assert_not_called()
            artifact["sha256"] = hashlib.sha256(b"ok").hexdigest()
            self.assertTrue(coordinator.stop_and_collect({"a": "id"}, root)["complete"])
            client.delete.assert_called_once()
            # Reopen an old-format directory using only its original distributed manifest.
            (root / ".collection.json").unlink()
            (root / "a/.checkpoint.json").unlink()
            with self.assertRaisesRegex(ValueError, "distributed manifest"):
                coordinator.stop_and_collect({"a": "wrong-capture"}, root)
            self.assertFalse((root / ".collection.json").exists())
            self.assertTrue(coordinator.stop_and_collect({"a": "id"}, root)["complete"])
            (root / "a.tar.gz").write_bytes(b"incomplete")
            with self.assertRaisesRegex(ValueError, "checkpoint archive changed"):
                coordinator.stop_and_collect({"a": "id"}, root)

    def test_stop_failure_retains_archive_as_partial_evidence(self) -> None:
        class FakeClient:
            def stop(self, _capture_id: str) -> dict:
                raise RuntimeError("stop response lost")

            def archive(self, _capture_id: str) -> bytes:
                body = io.BytesIO()
                with tarfile.open(fileobj=body, mode="w:gz") as archive:
                    payload = b"{}\n"
                    info = tarfile.TarInfo("capture-a/clock.json")
                    info.size = len(payload)
                    archive.addfile(info, io.BytesIO(payload))
                return body.getvalue()

            def delete(self, _capture_id: str) -> dict:
                return {"status": "deleted"}

        coordinator = DistributedCaptureCoordinator(
            [NodeEndpoint("node-a", "http://node-a")]
        )
        coordinator.clients = {"node-a": FakeClient()}

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = coordinator.stop_and_collect(
                {"node-a": "capture-a"}, root
            )

            self.assertFalse(manifest["complete"])
            failure = manifest["failures"]["node-a"]
            self.assertEqual(failure["stage"], "stop")
            self.assertEqual(failure["partial_archive"], "partial/node-a.tar.gz")
            self.assertTrue(
                (root / "partial/node-a/capture-a/clock.json").is_file()
            )

    def test_archive_extraction_rejects_parent_traversal(self) -> None:
        with TemporaryDirectory() as temporary:
            body = io.BytesIO()
            with tarfile.open(fileobj=body, mode="w:gz") as archive:
                info = tarfile.TarInfo("../escape.txt")
                payload = b"escape"
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
            with self.assertRaisesRegex(ValueError, "unsafe archive path"):
                safe_extract_tar_gz(body.getvalue(), Path(temporary))


class AgentAssemblyTest(unittest.TestCase):
    def test_gac_only_statement_does_not_require_regional_evidence(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan = {
                "Query Text": "SELECT 1::bigint AS smoke_value",
                "Plan": {
                    "Node Type": "Result",
                    "Actual Rows": 1,
                    "Plan Rows": 1,
                },
            }
            write_distributed_capture(
                root,
                {
                    "gac-1": (
                        {
                            "node_id": "gac-1",
                            "logical_region": "global",
                            "node_role": "gac",
                        },
                        [plan_document(plan, "trace-local", 100, 1.0)],
                    )
                },
            )

            bundle = assemble_trace_bundle(root, trace_token="trace-local")
            trace = build_trace_document(bundle)

            self.assertEqual(bundle["regional_plans"], [])
            self.assertEqual(bundle["worker_actual_plans"], [])
            self.assertEqual(
                bundle["correlation"]["regional"]["method"],
                "not_applicable_no_remote_sql",
            )
            self.assertTrue(trace["operator_execution_graph"]["nodes"])

    def test_assembly_rejects_multiple_root_gac_statements(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture_id = "capture-gac-1"
            capture_dir = root / "gac-1" / capture_id
            capture_dir.mkdir(parents=True)
            documents = [
                plan_document(
                    {"Plan": {"Node Type": "Result"}},
                    "trace-a",
                    100 + ordinal,
                    float(ordinal),
                )
                for ordinal in (1, 2)
            ]
            (capture_dir / "postgres-hook-events.json").write_text(
                json.dumps({"documents": documents}), encoding="utf-8"
            )
            (root / "distributed-capture.json").write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-distributed-capture-v1",
                        "nodes": {
                            "gac-1": {
                                "capture": {
                                    "capture_id": capture_id,
                                    "node": {
                                        "node_id": "gac-1",
                                        "logical_region": "global",
                                        "node_role": "gac",
                                    },
                                }
                            }
                        },
                        "clock_alignment": {},
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "exactly one root GAC statement"):
                assemble_trace_bundle(root, trace_token="trace-a")

    def test_fdw_async_metadata_is_normalized_for_the_timeline(self) -> None:
        context = normalize_fdw_async_context(
            {
                "source": "agent_pre_capture_database_context",
                "enable_async_append": "on",
                "servers": [
                    {
                        "server_name": "eu_citus",
                        "options": ["host=10.0.0.1", "async_capable=true"],
                    }
                ],
                "foreign_tables": [
                    {
                        "relation": "fdw_eu.events",
                        "server_name": "eu_citus",
                        "options": ["async_capable=false"],
                    }
                ],
            }
        )

        self.assertTrue(context["enable_async_append"])
        self.assertTrue(context["servers"][0]["async_capable"])
        self.assertFalse(context["foreign_table_overrides"][0]["async_capable"])

    def test_worker_global_pid_can_be_matched_without_retaining_query_text(self) -> None:
        fixture = trace_bundle()
        regional = {"plan": fixture["regional_plans"][0]["plan"]}
        records = fixture["worker_actual_plans"]
        workers = {
            ("eu", int(records[0]["global_pid"])): [
                (
                    {"logical_region": "eu"},
                    {
                        "source_text_sha256": hashlib.sha256(
                            record["query_text"].encode("utf-8")
                        ).hexdigest(),
                        "plan": record["plan"],
                    },
                )
                for record in records
            ],
            ("eu", 9999): [
                (
                    {"logical_region": "eu"},
                    {
                        "source_text_sha256": hashlib.sha256(
                            b"SELECT count(*) FROM unrelated"
                        ).hexdigest(),
                        "plan": {"Plan": {"Node Type": "Aggregate"}},
                    },
                )
            ],
        }

        self.assertEqual(
            infer_global_pid(regional, "eu", workers),
            int(records[0]["global_pid"]),
        )

    def test_direct_gpid_accepts_fully_exposed_coordinator_local_tasks(self) -> None:
        fixture = trace_bundle()
        regional = {"plan": fixture["regional_plans"][0]["plan"]}
        job = regional["plan"]["Plan"]["Distributed Query"]["Job"]
        job["Task Count"] = 1
        job["Tasks"] = [job["Tasks"][0]]
        job["Tasks"][0]["Node"] = "host=10.0.0.10 port=5432 dbname=app"

        self.assertTrue(
            all_declared_tasks_are_coordinator_local(
                regional,
                "10.0.0.10:5432",
            )
        )
        self.assertEqual(
            infer_regional_global_pids(
                regional,
                [],
                "eu",
                {},
                coordinator_endpoint="10.0.0.10:5432",
                preferred_global_pid=1000005001,
                preferred_method="direct_citus_backend_gpid",
            ),
            ([1000005001], "direct_citus_backend_gpid_coordinator_local_tasks"),
        )

    def test_measured_local_fdw_cursor_uses_its_own_backend_without_workers(self) -> None:
        scan = {"Node Type": "Index Only Scan", "Relation Name": "events", "Actual Loops": 1}
        document = {"citus_backend_global_pid": 1001, "plan": {"Plan": {
            "Node Type": "Subquery Scan", "Actual Loops": 1, "Plans": [scan],
        }}}
        self.assertEqual(
            infer_regional_global_pids(document, [], "eu", {}, preferred_global_pid=1001),
            ([1001], "direct_citus_backend_gpid_local_plan"),
        )
        for root, nested, gpid in (
            (scan, [], 999),  # sampled or batch identity alone
            (scan, [{"capture_role": "task_plan"}], 1001),
            ({"Node Type": "Seq Scan", "Relation Name": "events"}, [], 1001),
            ({"Node Type": "Foreign Scan", "Actual Loops": 1}, [], 1001),
            ({"Node Type": "Custom Scan", "Actual Loops": 1, "Plans": [scan]}, [], 1001),
        ):
            with self.subTest(root=root, nested=nested, gpid=gpid):
                with self.assertRaisesRegex(ValueError, "no exact worker identity"):
                    infer_regional_global_pids(
                        {**document, "plan": {"Plan": root}}, nested, "eu", {},
                        preferred_global_pid=gpid,
                    )

    def test_coordinator_local_identity_requires_all_declared_tasks(self) -> None:
        fixture = trace_bundle()
        regional = {"plan": fixture["regional_plans"][0]["plan"]}
        job = regional["plan"]["Plan"]["Distributed Query"]["Job"]
        job["Tasks"] = [job["Tasks"][0]]
        job["Tasks"][0]["Node"] = "host=10.0.0.10 port=5432 dbname=app"

        self.assertFalse(
            all_declared_tasks_are_coordinator_local(
                regional,
                "10.0.0.10:5432",
            )
        )

    def test_golden_prof_demo_identical_untraced_sql_isolated_by_lineage(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            prof_demo_user_oid = 22001
            app_database_oid = 16384
            target_global_pid = int(fixture["worker_actual_plans"][0]["global_pid"])
            foreign_global_pid = target_global_pid + 9000
            expected_sql = fixture["regional_plans"][0]["source_remote_sql"]
            regional = plan_document(
                {
                    **fixture["regional_plans"][0]["plan"],
                    "Query Text": expected_sql,
                },
                "trace-a",
                5001,
                25.0,
            )
            regional.update(
                {
                    "trace_id": None,
                    "capture_window_id": "capture-concurrent-identical",
                    "query_id": 777,
                    "database_oid": app_database_oid,
                    "user_oid": prof_demo_user_oid,
                    "source_text_sha256": correlation_sql_hash(expected_sql),
                    "correlation_text_sha256": correlation_sql_hash(expected_sql),
                    "global_pid": target_global_pid,
                    "global_pid_source": "pg_catalog.citus_backend_gpid",
                    "citus_backend_global_pid": target_global_pid,
                    "global_pid_consistent": True,
                }
            )
            foreign_regional = plan_document(
                {
                    **fixture["regional_plans"][0]["plan"],
                    "Query Text": expected_sql,
                },
                "application-session-without-citracer-trace",
                5002,
                25.0,
            )
            foreign_regional.update(
                {
                    "trace_id": None,
                    "capture_window_id": "capture-concurrent-identical",
                    "query_id": 777,
                    "database_oid": app_database_oid,
                    "user_oid": prof_demo_user_oid,
                    "source_text_sha256": correlation_sql_hash(expected_sql),
                    "correlation_text_sha256": correlation_sql_hash(expected_sql),
                }
            )
            target_workers = []
            for record in fixture["worker_actual_plans"]:
                document = worker_document(record)
                document.update(
                    {
                        "trace_id": None,
                        "capture_window_id": "capture-concurrent-identical",
                        "query_id": 777,
                        "database_oid": app_database_oid,
                        "source_text_sha256": hashlib.sha256(
                            record["query_text"].encode("utf-8")
                        ).hexdigest(),
                        "user_oid": prof_demo_user_oid,
                    }
                )
                target_workers.append(document)
            foreign_workers = []
            for record in fixture["worker_actual_plans"]:
                document = worker_document(record)
                document.update(
                    {
                        "global_pid": foreign_global_pid,
                        "application_name": f"citus_internal gpid={foreign_global_pid}",
                        "trace_id": None,
                        "capture_window_id": "capture-concurrent-identical",
                        "query_id": 777,
                        "database_oid": app_database_oid,
                        "source_text_sha256": hashlib.sha256(
                            record["query_text"].encode("utf-8")
                        ).hexdigest(),
                        "user_oid": prof_demo_user_oid,
                    }
                )
                foreign_workers.append(document)
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {"node_id": "eu-coord", "logical_region": "eu", "node_role": "coordinator"},
                    [regional, foreign_regional],
                ),
                "eu-worker-1": (
                    {"node_id": "eu-worker-1", "logical_region": "eu", "node_role": "worker"},
                    [target_workers[0], foreign_workers[0]],
                ),
                "eu-worker-2": (
                    {"node_id": "eu-worker-2", "logical_region": "eu", "node_role": "worker"},
                    [target_workers[1], foreign_workers[1]],
                ),
            }
            write_distributed_capture(root, nodes)
            activity_path = (
                root
                / "eu-coord"
                / "capture-eu-coord"
                / "postgres-activity.jsonl"
            )
            activity_path.write_text(
                json.dumps(
                    {
                        "sampled_at_unix": 1000.01,
                        "activities": [
                            {
                                "pid": 5001,
                                "application_name": "trace-a",
                                "global_pid": target_global_pid,
                                "state": "active",
                            },
                            {
                                "pid": 5002,
                                "application_name": "application-session-without-citracer-trace",
                                "global_pid": foreign_global_pid,
                                "state": "active",
                            }
                        ],
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "sampled_at_unix": 1000.02,
                        "activities": [
                            {
                                "pid": 5001,
                                "application_name": "trace-a",
                                "global_pid": foreign_global_pid,
                                "state": "active",
                            }
                        ],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            self.assertEqual(regional["query_id"], foreign_regional["query_id"])
            self.assertEqual(regional["user_oid"], foreign_regional["user_oid"])
            self.assertEqual(regional["database_oid"], foreign_regional["database_oid"])
            self.assertEqual(
                regional["correlation_text_sha256"],
                foreign_regional["correlation_text_sha256"],
            )
            self.assertNotEqual(
                regional["backend_started_at_unix"],
                foreign_regional["backend_started_at_unix"],
            )

            bundle = assemble_trace_bundle(
                root,
                trace_token="trace-a",
                capture_membership_token="capture-concurrent-identical",
            )

            self.assertEqual(len(bundle["regional_plans"]), 1)
            self.assertEqual(bundle["regional_plans"][0]["coordinator_pid"], "5001")
            self.assertEqual(bundle["regional_plans"][0]["global_pid"], str(target_global_pid))
            self.assertEqual(
                bundle["regional_plans"][0]["global_pid_correlation_method"],
                "direct_citus_backend_gpid",
            )
            self.assertEqual(
                bundle["regional_plans"][0]["sampled_citus_global_pids"],
                sorted([target_global_pid, foreign_global_pid]),
            )
            self.assertEqual(
                bundle["regional_plans"][0]["backend_lineage_id"],
                "eu-coord:16384:5001:900.005001",
            )
            self.assertEqual(
                {record["global_pid"] for record in bundle["worker_actual_plans"]},
                {str(target_global_pid)},
            )
            self.assertEqual(
                {record["user_oid"] for record in bundle["worker_actual_plans"]},
                {prof_demo_user_oid},
            )
            self.assertTrue(
                all(
                    record["backend_lineage_id"]
                    for record in bundle["worker_actual_plans"]
                )
            )
            self.assertEqual(bundle["correlation"]["worker"]["lineage_accepted_count"], 2)
            self.assertEqual(bundle["correlation"]["worker"]["rejected_foreign_count"], 2)
            self.assertEqual(bundle["correlation"]["regional"]["candidate_count"], 2)
            self.assertEqual(bundle["correlation"]["regional"]["rejected_count"], 1)
            self.assertFalse(
                bundle["correlation"]["worker"]["query_id_or_sql_hash_alone_is_sufficient"]
            )

    def test_distributed_artifacts_assemble_into_a_valid_trace(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            fixture["worker_actual_plans"][0]["backend_statement_sequence"] = 17
            fixture["worker_actual_plans"][0][
                "parent_backend_statement_sequence"
            ] = 16
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {
                        "node_id": "eu-coord",
                        "logical_region": "eu",
                        "node_role": "coordinator",
                    },
                    [
                        plan_document(
                            {
                                **fixture["regional_plans"][0]["plan"],
                                "Query Text": fixture["regional_plans"][0]["source_remote_sql"],
                            },
                            "trace-a-eu",
                            5001,
                            20.0,
                        )
                    ],
                ),
                "eu-worker-1": (
                    {
                        "node_id": "eu-worker-1",
                        "logical_region": "eu",
                        "node_role": "worker",
                        "database_endpoint": "10.0.0.1",
                    },
                    [worker_document(fixture["worker_actual_plans"][0])],
                ),
                "eu-worker-2": (
                    {
                        "node_id": "eu-worker-2",
                        "logical_region": "eu",
                        "node_role": "worker",
                        "database_endpoint": "10.0.0.2",
                    },
                    [worker_document(fixture["worker_actual_plans"][1])],
                ),
            }
            for node_id, (_identity, documents) in nodes.items():
                for document in documents:
                    document["settings_snapshot_id"] = f"sha256:{node_id}"
                    document["effective_settings"] = {
                        "work_mem": {
                            "value": "256MB" if node_id == "gac-1" else "64MB",
                            "capture_scope": "target_backend",
                        }
                    }
            manifest_nodes = {}
            for node_id, (identity, documents) in nodes.items():
                capture_id = f"capture-{node_id}"
                capture_dir = root / node_id / capture_id
                capture_dir.mkdir(parents=True)
                (capture_dir / "auto-explain-postgres.json").write_text(
                    json.dumps({"documents": documents}), encoding="utf-8"
                )
                manifest_nodes[node_id] = {
                    "capture": {
                        "capture_id": capture_id,
                        "node": identity,
                        "status": "complete",
                    }
                }
            (root / "distributed-capture.json").write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-distributed-capture-v1",
                        "nodes": manifest_nodes,
                        "clock_alignment": {},
                    }
                ),
                encoding="utf-8",
            )

            bundle = assemble_trace_bundle(root, trace_token="trace-a")
            document = build_trace_document(bundle)

            self.assertEqual(len(bundle["regional_plans"]), 1)
            self.assertEqual(len(bundle["worker_actual_plans"]), 2)
            self.assertEqual(
                bundle["worker_actual_plans"][0]["backend_statement_sequence"],
                17,
            )
            self.assertEqual(
                bundle["worker_actual_plans"][0][
                    "parent_backend_statement_sequence"
                ],
                16,
            )
            settings = bundle["execution_context"]["target_backend_settings"]
            self.assertEqual(settings["availability"], "observed")
            self.assertEqual(settings["coverage"]["status"], "complete")
            self.assertEqual(settings["coverage"]["expected_backend_count"], 4)
            self.assertEqual(settings["coverage"]["observed_backend_count"], 4)
            self.assertEqual(
                settings["gac"]["effective_settings"]["work_mem"]["value"],
                "256MB",
            )
            self.assertEqual(
                {record["settings_snapshot_id"] for record in settings["regional"]},
                {"sha256:eu-coord"},
            )
            self.assertEqual(
                {record["settings_snapshot_id"] for record in settings["workers"]},
                {"sha256:eu-worker-1", "sha256:eu-worker-2"},
            )
            self.assertTrue(document["validation"]["complete"])

    def test_structured_hook_is_primary_when_auto_explain_crosscheck_exists(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture = root / "gac-1" / "capture-gac-1"
            capture.mkdir(parents=True)
            hook = plan_document(
                {"Plan": {"Node Type": "Result", "Actual Rows": 1}},
                "trace-a",
                10,
                1.0,
            )
            auto = plan_document(
                {"Plan": {"Node Type": "Result", "Actual Rows": 999}},
                "trace-a",
                10,
                1.0,
            )
            (capture / "postgres-hook-events.json").write_text(
                json.dumps({"documents": [hook]}), encoding="utf-8"
            )
            (capture / "auto-explain-postgres.json").write_text(
                json.dumps({"documents": [auto]}), encoding="utf-8"
            )
            distributed = {
                "nodes": {
                    "gac-1": {
                        "capture": {
                            "capture_id": "capture-gac-1",
                            "node": {
                                "node_id": "gac-1",
                                "logical_region": "global",
                                "node_role": "gac",
                            },
                        }
                    }
                }
            }

            payload = load_node_payloads(root, distributed)["gac-1"]

            self.assertEqual(payload["plan_source"], "postgres_executor_hook")
            self.assertEqual(payload["crosscheck_document_count"], 1)
            self.assertEqual(
                payload["plan_documents"][0]["plan"]["Plan"]["Actual Rows"],
                1,
            )

    def test_hook_cleanup_status_is_retained_in_capture_diagnostics(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture = root / "gac-1" / "capture-gac-1"
            capture.mkdir(parents=True)
            cleanup = {
                "requested": True,
                "removed": ["batch-1.jsonl"],
                "retained_invalid": [],
                "errors": [],
            }
            (capture / "postgres-hook-events.json").write_text(
                json.dumps({"documents": [], "cleanup": cleanup}), encoding="utf-8"
            )
            distributed = {
                "nodes": {
                    "gac-1": {
                        "capture": {
                            "capture_id": "capture-gac-1",
                            "node": {
                                "node_id": "gac-1",
                                "logical_region": "global",
                                "node_role": "gac",
                            },
                        }
                    }
                }
            }

            payload = load_node_payloads(root, distributed)["gac-1"]

            self.assertEqual(payload["capture_diagnostics"][0]["cleanup"], cleanup)

    def test_hook_spool_sizes_are_retained_in_capture_diagnostics(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture = root / "gac-1" / "capture-gac-1"
            capture.mkdir(parents=True)
            (capture / "postgres-hook-events.json").write_text(
                json.dumps(
                    {
                        "documents": [],
                        "inspected_size_bytes": 8192,
                        "selected_size_bytes": 2048,
                    }
                ),
                encoding="utf-8",
            )
            distributed = {
                "nodes": {
                    "gac-1": {
                        "capture": {
                            "capture_id": "capture-gac-1",
                            "node": {
                                "node_id": "gac-1",
                                "logical_region": "global",
                                "node_role": "gac",
                            },
                        }
                    }
                }
            }

            diagnostic = load_node_payloads(root, distributed)["gac-1"][
                "capture_diagnostics"
            ][0]

            self.assertEqual(diagnostic["inspected_size_bytes"], 8192)
            self.assertEqual(diagnostic["selected_size_bytes"], 2048)

    def test_legacy_hook_spool_sizes_remain_unavailable(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            capture = root / "gac-1" / "capture-gac-1"
            capture.mkdir(parents=True)
            (capture / "postgres-hook-events.json").write_text(
                json.dumps({"documents": []}), encoding="utf-8"
            )
            distributed = {
                "nodes": {
                    "gac-1": {
                        "capture": {
                            "capture_id": "capture-gac-1",
                            "node": {
                                "node_id": "gac-1",
                                "logical_region": "global",
                                "node_role": "gac",
                            },
                        }
                    }
                }
            }

            diagnostic = load_node_payloads(root, distributed)["gac-1"][
                "capture_diagnostics"
            ][0]

            self.assertIsNone(diagnostic["inspected_size_bytes"])
            self.assertIsNone(diagnostic["selected_size_bytes"])

    def test_regional_capture_window_rejects_unrelated_plan(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            expected_sql = fixture["regional_plans"][0]["source_remote_sql"]
            expected = plan_document(
                {
                    **fixture["regional_plans"][0]["plan"],
                    "Query Text": expected_sql,
                },
                "ordinary-client",
                5001,
                20.0,
            )
            expected.update(
                {
                    "trace_id": None,
                    "capture_window_id": "trace-a--eu-coord",
                    "source_text_sha256": hashlib.sha256(expected_sql.encode()).hexdigest(),
                }
            )
            unrelated = plan_document(
                {
                    "Query Text": "SELECT count(*) FROM unrelated",
                    "Plan": {"Node Type": "Aggregate"},
                },
                "another-client",
                5002,
                50.0,
            )
            unrelated.update(
                {
                    "trace_id": None,
                    "capture_window_id": "trace-a--eu-coord",
                    "source_text_sha256": hashlib.sha256(
                        b"SELECT count(*) FROM unrelated"
                    ).hexdigest(),
                }
            )
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {"node_id": "eu-coord", "logical_region": "eu", "node_role": "coordinator"},
                    [expected, unrelated],
                ),
                "eu-worker-1": (
                    {"node_id": "eu-worker-1", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][0])],
                ),
                "eu-worker-2": (
                    {"node_id": "eu-worker-2", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][1])],
                ),
            }
            write_distributed_capture(root, nodes)

            bundle = assemble_trace_bundle(
                root,
                trace_token="trace-a",
                capture_membership_token="trace-a--eu-coord",
            )

            self.assertEqual(len(bundle["regional_plans"]), 1)
            self.assertEqual(bundle["correlation"]["regional"]["candidate_count"], 2)
            self.assertEqual(bundle["correlation"]["regional"]["rejected_count"], 1)

    def test_redacted_regional_plan_uses_matching_gac_remote_sql(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            expected_sql = fixture["regional_plans"][0]["source_remote_sql"]
            regional = plan_document(
                fixture["regional_plans"][0]["plan"],
                "postgres_fdw",
                5001,
                20.0,
            )
            regional.update(
                {
                    "trace_id": None,
                    "capture_window_id": "capture-batch-a",
                    "correlation_text_sha256": correlation_sql_hash(expected_sql),
                }
            )
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {"node_id": "eu-coord", "logical_region": "eu", "node_role": "coordinator"},
                    [regional],
                ),
                "eu-worker-1": (
                    {"node_id": "eu-worker-1", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][0])],
                ),
                "eu-worker-2": (
                    {"node_id": "eu-worker-2", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][1])],
                ),
            }
            write_distributed_capture(root, nodes)

            bundle = assemble_trace_bundle(
                root,
                trace_token="trace-a",
                capture_membership_token="capture-batch-a",
            )

            self.assertEqual(
                bundle["regional_plans"][0]["source_remote_sql"], expected_sql
            )

    def test_concurrent_capture_batch_keeps_query_trace_identity_separate(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            expected_sql = fixture["regional_plans"][0]["source_remote_sql"]
            expected = plan_document(
                {
                    **fixture["regional_plans"][0]["plan"],
                    "Query Text": expected_sql,
                },
                "query-trace-a-fdw-session",
                5001,
                20.0,
            )
            expected.update(
                {
                    "trace_id": None,
                    "capture_window_id": "capture-batch-a",
                    "source_text_sha256": hashlib.sha256(b"FETCH 100 FROM c1").hexdigest(),
                }
            )
            unrelated = plan_document(
                {
                    "Query Text": "SELECT count(*) FROM unrelated",
                    "Plan": {"Node Type": "Aggregate"},
                },
                "query-trace-b-fdw-session",
                5002,
                50.0,
            )
            unrelated.update(
                {
                    "trace_id": None,
                    "capture_window_id": "capture-batch-a",
                    "source_text_sha256": hashlib.sha256(
                        b"SELECT count(*) FROM unrelated"
                    ).hexdigest(),
                }
            )
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "query-trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {"node_id": "eu-coord", "logical_region": "eu", "node_role": "coordinator"},
                    [expected, unrelated],
                ),
                "eu-worker-1": (
                    {"node_id": "eu-worker-1", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][0])],
                ),
                "eu-worker-2": (
                    {"node_id": "eu-worker-2", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][1])],
                ),
            }
            write_distributed_capture(root, nodes)

            bundle = assemble_trace_bundle(
                root,
                trace_token="query-trace-a",
                capture_membership_token="capture-batch-a",
            )

            self.assertEqual(bundle["capture_membership_token"], "capture-batch-a")
            self.assertEqual(len(bundle["regional_plans"]), 1)
            self.assertEqual(
                bundle["correlation"]["regional"]["method"],
                "explicit_fdw_application_trace",
            )
            self.assertEqual(bundle["correlation"]["regional"]["candidate_count"], 2)
            self.assertEqual(bundle["correlation"]["regional"]["rejected_count"], 1)

    def test_explicit_trace_does_not_promote_sourceless_citus_subplans(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = trace_bundle()
            expected_sql = fixture["regional_plans"][0]["source_remote_sql"]
            regional_root = plan_document(
                {
                    **fixture["regional_plans"][0]["plan"],
                    "Query Text": expected_sql,
                },
                "trace-a",
                5001,
                25.0,
            )
            sourceless_subplan = plan_document(
                {"Plan": {"Node Type": "Custom Scan"}},
                "trace-a",
                5001,
                0.0,
            )
            nodes = {
                "gac-1": (
                    {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
                    [plan_document(fixture["gac_plan"], "trace-a", 8000, 25.0)],
                ),
                "eu-coord": (
                    {
                        "node_id": "eu-coord",
                        "logical_region": "eu",
                        "node_role": "coordinator",
                    },
                    [regional_root, sourceless_subplan],
                ),
                "eu-worker-1": (
                    {"node_id": "eu-worker-1", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][0])],
                ),
                "eu-worker-2": (
                    {"node_id": "eu-worker-2", "logical_region": "eu", "node_role": "worker"},
                    [worker_document(fixture["worker_actual_plans"][1])],
                ),
            }
            write_distributed_capture(root, nodes)

            bundle = assemble_trace_bundle(root, trace_token="trace-a")

            self.assertEqual(len(bundle["regional_plans"]), 1)
            self.assertEqual(bundle["regional_plans"][0]["source_remote_sql"], expected_sql)


def plan_document(plan: dict, application: str, pid: int, duration_ms: float) -> dict:
    return {
        "pid": pid,
        "backend_started_at_unix": 900.0 + pid / 1000000.0,
        "application_name": application,
        "global_pid": None,
        "duration_ms": duration_ms,
        "started_at_unix": 1000.0,
        "completed_at_unix": 1000.0 + duration_ms / 1000.0,
        "timing_source": "auto_explain_log_epoch_and_duration",
        "plan": plan,
    }


def worker_document(record: dict) -> dict:
    plan = dict(record["plan"])
    plan["Query Text"] = record["query_text"]
    document = {
        "pid": int(record["worker_pid"]),
        "backend_started_at_unix": (
            float(record["started_at_unix"])
            - float(record["duration_ms"]) / 1000.0
            - 1.0
        ),
        "application_name": f"citus_internal gpid={record['global_pid']}",
        "global_pid": int(record["global_pid"]),
        "duration_ms": record["duration_ms"],
        "started_at_unix": record["started_at_unix"],
        "completed_at_unix": record["finished_at_unix"],
        "timing_source": record["timing_source"],
        "plan": plan,
    }
    for key in ("backend_statement_sequence", "parent_backend_statement_sequence"):
        if key in record:
            document[key] = record[key]
    return document


def write_distributed_capture(root: Path, nodes: dict) -> None:
    manifest_nodes = {}
    for node_id, (identity, documents) in nodes.items():
        capture_id = f"capture-{node_id}"
        capture_dir = root / node_id / capture_id
        capture_dir.mkdir(parents=True)
        (capture_dir / "postgres-hook-events.json").write_text(
            json.dumps({"documents": documents}), encoding="utf-8"
        )
        manifest_nodes[node_id] = {
            "capture": {
                "capture_id": capture_id,
                "node": identity,
                "status": "complete",
            }
        }
    (root / "distributed-capture.json").write_text(
        json.dumps(
            {
                "schema_version": "citracer-distributed-capture-v1",
                "nodes": manifest_nodes,
                "clock_alignment": {},
            }
        ),
        encoding="utf-8",
    )


def hook_event(pid: int, global_pid: int) -> dict:
    return {
        "schema_version": 1,
        "source": "postgres_executor_hook",
        "node_id": "eu-worker-1",
        "node_role": "worker",
        "logical_region": "eu",
        "trace_id": None,
        "application_name": f"citus_internal gpid={global_pid}",
        "database_oid": 1,
        "user_oid": 10,
        "backend_pid": pid,
        "backend_started_at_unix": 90.0 + pid / 1000000.0,
        "query_id": pid * 100,
        "global_pid": global_pid,
        "nesting_level": 0,
        "started_at_unix": 100.0,
        "finished_at_unix": 100.5,
        "duration_ms": 500.0,
        "instrumentation": {"rows": True, "timing": False, "buffers": True, "wal": False},
        "status": "completed",
        "plan": {"Query Text": "SELECT 1", "Plan": {"Node Type": "Result"}},
    }


def lifecycle_event(pid: int, status: str) -> dict:
    return {
        "schema_version": 1,
        "source": "postgres_executor_lifecycle",
        "node_id": "eu-worker-1",
        "node_role": "worker",
        "logical_region": "eu",
        "trace_id": "trace-a",
        "capture_mode": "exact_propagated",
        "capture_window_id": "trace-a",
        "capture_window_generation": 1,
        "application_name": "citus_internal gpid=20",
        "source_text_sha256": "sha256:test",
        "database_oid": 1,
        "user_oid": 10,
        "backend_pid": pid,
        "query_id": pid * 100,
        "global_pid": 20,
        "nesting_level": 0,
        "backend_statement_sequence": 1,
        "parent_backend_statement_sequence": None,
        "started_at_unix": 100.0,
        "observed_at_unix": 100.1,
        "status": status,
        "reason": "executor_run_error" if status == "aborted" else None,
    }


def write_queue_status(
    path: Path,
    *,
    enqueued: int,
    persisted: int,
    batches_written: int = 0,
    dropped_full: int = 0,
    spool_guard_active: bool = False,
) -> None:
    (path / "citracer-status.json").write_text(
        json.dumps(
            {
                "schema_version": 4,
                "sampled_at_unix": time.time(),
                "queue_slots": 64,
                "event_bytes": 1048576,
                "depth": 0,
                "queued_events": 0,
                "capture_peak_depth": 0,
                "high_watermark": 0,
                "enqueued": enqueued,
                "dequeued": persisted,
                "persisted": persisted,
                "batches_written": batches_written,
                "dropped_full": dropped_full,
                "dropped_oversize": 0,
                "dropped_unavailable": 0,
                "dropped_window_budget": 0,
                "dropped_window_closed": 0,
                "dropped_spool_guard": 0,
                "spool_guard_trips": 0,
                "spool_guard_active": spool_guard_active,
                "write_failures": 0,
                "events_lost_on_write": 0,
                "target_enqueue_waits": 0,
                "target_enqueue_wait_ms": 0,
                "target_enqueue_timeouts": 0,
                "last_flush_at_unix": None,
            }
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    unittest.main()
