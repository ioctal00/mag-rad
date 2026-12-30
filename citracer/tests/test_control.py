from __future__ import annotations

import hashlib
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from citracer.agent.hardware import HARDWARE_INVENTORY_SCHEMA
from citracer.control.config import parse_controller_config
from citracer.control.examples import TraceExampleCatalog
from citracer.control.execution import (
    PsqlQueryExecutor,
    canonical_result_evidence,
    session_sql,
    wait_for_query_process,
)
from citracer.control.http import ControllerHTTPServer
from citracer.control.runtime import ControllerRuntime, trace_evidence_status
from citracer.control.sql_contract import one_sql_statement
from citracer.control.store import RUN_ID_RE, RunStore
from citracer.core.sql import has_top_level_order_by, trace_application_name
from citracer.reconstruction.canonical_trace import validate_graph_relation_contracts
from citracer.trace.document import TRACE_DOCUMENT_SCHEMA_VERSION, build_trace_document
from tests.fixtures import trace_bundle


def test_top_level_order_by_detection_ignores_nested_clauses_and_literals() -> None:
    assert has_top_level_order_by("SELECT * FROM events ORDER BY created_at") is True
    assert (
        has_top_level_order_by(
            "WITH ranked AS (SELECT * FROM events ORDER BY created_at) SELECT * FROM ranked"
        )
        is False
    )
    assert has_top_level_order_by("SELECT 'order by' AS note") is False


class FakeCoordinator:
    def hardware_inventory(self) -> dict[str, object]:
        return {
            "gac-1": {
                "schema_version": HARDWARE_INVENTORY_SCHEMA,
                "inventory_id": "hardware-node:gac",
                "node": {"node_id": "gac-1", "node_role": "gac"},
                "stable": {
                    "memory": {
                        "capacity_bytes": {
                            "availability": "observed",
                            "value": 8 * 1024**3,
                        }
                    }
                },
            },
            "eu-worker-1": {
                "status": "hardware_inventory_failed",
                "error": "node unavailable",
            },
        }

    def health(self) -> dict[str, object]:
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
        }

    def calibrate_clocks(
        self,
        *,
        samples: int = 3,
        tolerate_failures: bool = False,
    ) -> dict[str, object]:
        return {}

    def start(self, requests: dict[str, dict[str, object]]) -> dict[str, object]:
        return {node: {"capture_id": request["capture_id"]} for node, request in requests.items()}

    def stop_and_collect(
        self,
        captures: dict[str, str],
        output_dir: Path,
        *,
        delete_remote: bool,
        retain_archives: bool = True,
    ) -> dict[str, object]:
        output_dir.mkdir(parents=True, exist_ok=True)
        return {"schema_version": "test", "nodes": {}, "captures": captures}


class FakeExecutor:
    def schema_catalog(
        self,
        target: object,
        *,
        timeout_seconds: float,
    ) -> dict[str, object]:
        return {
            "schema_version": "citracer-database-schema-catalog-v1",
            "target_id": "gac",
            "database": "analytics",
            "namespace": {"public": {"events": ["tenant_id", "value"]}},
        }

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
    ) -> dict[str, object]:
        result = run_dir / "execution" / "result.csv"
        result.write_text("count\n2\n", encoding="utf-8")
        return {
            "status": "complete",
            "duration_ms": 12.5,
            "result_sha256": "a" * 64,
            "result_size_bytes": result.stat().st_size,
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


def test_unordered_result_hash_preserves_multiset_but_ignores_arrival_order() -> None:
    description = {
        "availability": "observed",
        "columns": [{"name": "value", "type": "integer"}],
    }
    left = canonical_result_evidence(
        b"value\n1\n2\n1\n",
        sql="SELECT value FROM values",
        declared_semantics=None,
        null_marker="__NULL__",
        result_description=description,
    )
    right = canonical_result_evidence(
        b"value\n2\n1\n1\n",
        sql="SELECT value FROM values",
        declared_semantics=None,
        null_marker="__NULL__",
        result_description=description,
    )

    assert left["result_semantics"] == "unordered_multiset"
    assert left["result_sha256"] == right["result_sha256"]
    assert left["column_type_signature_status"] == "observed"


def test_ordered_result_hash_records_row_order() -> None:
    description = {
        "availability": "observed",
        "columns": [{"name": "value", "type": "integer"}],
    }
    left = canonical_result_evidence(
        b"value\n1\n2\n",
        sql="SELECT value FROM values ORDER BY value",
        declared_semantics=None,
        null_marker="__NULL__",
        result_description=description,
    )
    right = canonical_result_evidence(
        b"value\n2\n1\n",
        sql="SELECT value FROM values ORDER BY value",
        declared_semantics=None,
        null_marker="__NULL__",
        result_description=description,
    )

    assert left["result_semantics"] == "ordered"
    assert left["result_sha256"] != right["result_sha256"]


def config(root: Path):
    return parse_controller_config(
        {
            "server_id": "controller-1",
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


class RunStoreTest(unittest.TestCase):
    def test_run_directory_is_chronologically_sortable_and_human_readable(self) -> None:
        with TemporaryDirectory() as temporary:
            store = RunStore(Path(temporary))
            first = store.create({"target_id": "gac", "sql": "SELECT 1", "label": "Tenant sum"})
            second = store.create({"target_id": "gac", "sql": "SELECT 2", "label": "Tenant sum"})

            self.assertRegex(first["run_id"], RUN_ID_RE)
            self.assertIn("--tenant-sum", first["run_id"])
            self.assertLess(first["run_id"], second["run_id"])
            self.assertTrue((store.path(first["run_id"]) / "query.sql").is_file())

    def test_run_state_persists_execution_deadline_inputs(self) -> None:
        with TemporaryDirectory() as temporary:
            store = RunStore(Path(temporary))
            state = store.create(
                {
                    "target_id": "gac",
                    "sql": "SELECT pg_sleep(1)",
                    "label": "deadline",
                    "timeout_seconds": 300,
                }
            )

            self.assertEqual(state["timeout_seconds"], 300.0)
            self.assertIsNone(state["execution_started_at_unix"])

            updated = store.update(
                state["run_id"],
                phase="executing_sql",
                execution_started_at_unix=1234.5,
            )
            reloaded = store.get(state["run_id"])

            self.assertEqual(updated["execution_started_at_unix"], 1234.5)
            self.assertEqual(reloaded["execution_started_at_unix"], 1234.5)
            self.assertEqual(reloaded["timeout_seconds"], 300.0)

    def test_artifact_path_cannot_escape_run_root(self) -> None:
        with TemporaryDirectory() as temporary:
            store = RunStore(Path(temporary))
            state = store.create({"target_id": "gac", "sql": "SELECT 1", "label": "q"})
            with self.assertRaisesRegex(ValueError, "leaves the run directory"):
                store.artifact_path(state["run_id"], "../../outside")

    def test_only_terminal_runs_can_be_deleted(self) -> None:
        with TemporaryDirectory() as temporary:
            store = RunStore(Path(temporary))
            state = store.create({"target_id": "gac", "sql": "SELECT 1", "label": "q"})
            with self.assertRaisesRegex(ValueError, "cannot delete active run"):
                store.delete(state["run_id"])

            store.update(state["run_id"], status="complete", phase="complete")
            removed = store.delete(state["run_id"])

            self.assertEqual(removed["status"], "deleted")
            self.assertGreater(removed["removed_size_bytes"], 0)
            with self.assertRaises(KeyError):
                store.get(state["run_id"])


class QueryExecutionContractTest(unittest.TestCase):
    def test_query_waiter_records_completion_without_50ms_poll_quantization(self) -> None:
        class ShortProcess:
            def wait(self, timeout=None):
                time.sleep(0.008)
                return 0

        with TemporaryDirectory() as temporary:
            result = Path(temporary) / "result.csv"
            result.write_bytes(b"value\n1\n")
            started = time.monotonic()
            exit_code, timed_out, result_limit_exceeded = wait_for_query_process(
                ShortProcess(),
                result_path=result,
                timeout_seconds=1.0,
                max_result_bytes=1024,
            )
            elapsed = time.monotonic() - started

        self.assertEqual(exit_code, 0)
        self.assertFalse(timed_out)
        self.assertFalse(result_limit_exceeded)
        self.assertLess(elapsed, 0.04)

    def test_controller_rejects_target_timeout_above_hard_limit(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(ValueError, "must be between 1 and 300"):
                parse_controller_config(
                    {
                        "server_id": "controller-1",
                        "data_dir": str(root / "data"),
                        "nodes_file": str(root / "nodes.json"),
                        "targets": [
                            {
                                "target_id": "gac",
                                "node_id": "gac-1",
                                "database": "analytics",
                                "max_query_seconds": 301,
                            }
                        ],
                    }
                )

    @patch("citracer.control.execution.subprocess.run")
    def test_schema_catalog_preserves_schema_table_and_column_names(self, run) -> None:
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps(
            {"public": {"events": ["tenant_id", "value"]}}
        )
        executor = PsqlQueryExecutor(max_result_bytes=1024)

        catalog = executor.schema_catalog(config(Path("/tmp")).targets[0])

        self.assertEqual(catalog["target_id"], "gac")
        self.assertEqual(
            catalog["namespace"],
            {"public": {"events": ["tenant_id", "value"]}},
        )
        self.assertIn("information_schema.columns", run.call_args.args[0][-1])

    def test_session_sql_activates_only_the_explicit_gac_session(self) -> None:
        script = session_sql(
            "SELECT count(*) FROM events",
            trace_id="20260814T120000.000000Z--count-events",
            timeout_seconds=30,
            read_only=True,
        )

        self.assertNotIn("SET citracer.enabled", script)
        self.assertIn(
            f"SET application_name = '{trace_application_name('20260814T120000.000000Z--count-events')}'",
            script,
        )
        self.assertIn("SET postgres_fdw.application_name = '%a'", script)
        self.assertIn("SET citracer.trace_id", script)
        self.assertIn("SET default_transaction_read_only = on", script)
        self.assertIn("BEGIN READ ONLY", script)
        self.assertTrue(script.rstrip().endswith("COMMIT;"))

    def test_session_sql_applies_allowlisted_settings_inside_transaction(self) -> None:
        script = session_sql(
            "SELECT count(*) FROM events",
            trace_id="trace-settings",
            timeout_seconds=30,
            read_only=True,
            session_settings={"work_mem": "64MB", "jit": "off", "lock_timeout": "5s"},
        )

        self.assertIn("SET LOCAL work_mem = '64MB';", script)
        self.assertIn("SET LOCAL jit = 'off';", script)
        self.assertIn("SET LOCAL lock_timeout = '5s';", script)
        self.assertLess(script.index("BEGIN READ ONLY"), script.index("SET LOCAL lock_timeout"))

        with self.assertRaisesRegex(ValueError, "not allowlisted"):
            session_sql("SELECT 1", trace_id="trace-settings", timeout_seconds=30,
                        read_only=True, session_settings={"statement_timeout": "0"})
        self.assertLess(script.index("BEGIN READ ONLY"), script.index("SET LOCAL work_mem"))

    def test_run_request_rejects_non_allowlisted_session_setting(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            with self.assertRaisesRegex(ValueError, "not allowlisted"):
                runtime.parse_run_request(
                    {
                        "target_id": "gac",
                        "sql": "SELECT 1",
                        "session_settings": {"shared_preload_libraries": "x"},
                    }
                )
            runtime.close()

    def test_run_request_retains_normalized_session_settings(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            request = runtime.parse_run_request(
                {
                    "target_id": "gac",
                    "sql": "SELECT 1",
                    "session_settings": {"work_mem": "64MB", "jit": False},
                }
            )
            self.assertEqual(
                request["session_settings"], {"jit": "False", "work_mem": "64MB"}
            )
            runtime.close()

    def test_run_request_rejects_psql_meta_commands(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            with self.assertRaisesRegex(ValueError, "meta-commands"):
                runtime.parse_run_request({"target_id": "gac", "sql": "SELECT 1;\n\\! id"})
            runtime.close()

    def test_run_request_retains_dataset_snapshot_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            request = runtime.parse_run_request(
                {
                    "target_id": "gac",
                    "sql": "SELECT 1",
                    "dataset_snapshot_id": "dataset-readiness-a",
                }
            )
            self.assertEqual(request["dataset_snapshot_id"], "dataset-readiness-a")
            runtime.close()

    def test_trace_contract_accepts_semicolons_inside_sql_literals(self) -> None:
        sql = "SELECT ';' AS value, $$a;b$$ AS body;"

        self.assertEqual(one_sql_statement(sql), "SELECT ';' AS value, $$a;b$$ AS body")

    def test_trace_contract_rejects_multiple_root_statements(self) -> None:
        with self.assertRaisesRegex(ValueError, "exactly one SQL statement"):
            one_sql_statement("SELECT 1; SELECT 2")


class ControllerRuntimeTest(unittest.TestCase):
    def test_system_node_health_discovery_preserves_unreachable_nodes(self) -> None:
        class DiscoveryCoordinator(FakeCoordinator):
            def health(self) -> dict[str, object]:
                raise AssertionError("strict capture preflight must not serve UI discovery")

            def health_report(self) -> dict[str, object]:
                return {
                    "gac-1": {
                        "status": "ok",
                        "node": {"node_id": "gac-1", "node_role": "gac"},
                    },
                    "eu-worker-1": {
                        "status": "node_health_failed",
                        "error": "connection refused",
                    },
                }

        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=DiscoveryCoordinator(),
                query_executor=FakeExecutor(),
            )
            system = runtime.system(include_node_health=True)
            runtime.close()

        self.assertEqual(system["nodes"]["gac-1"]["status"], "ok")
        self.assertEqual(
            system["nodes"]["eu-worker-1"]["status"],
            "node_health_failed",
        )

    def test_database_schema_uses_the_selected_target(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            catalog = runtime.database_schema("gac")
            runtime.close()

            self.assertEqual(catalog["target_id"], "gac")
            self.assertEqual(
                catalog["namespace"],
                {"public": {"events": ["tenant_id", "value"]}},
            )

    def test_manual_hardware_refresh_is_stored_and_exposed_by_system(self) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )

            self.assertEqual(
                runtime.hardware_inventory()["availability"], "unavailable"
            )
            refreshed = runtime.refresh_hardware_inventory()
            system = runtime.system()
            runtime.close()

            self.assertEqual(refreshed["availability"], "partial")
            self.assertIn("gac-1", refreshed["nodes"])
            self.assertIn("eu-worker-1", refreshed["failures"])
            self.assertEqual(
                runtime.hardware_inventory()["inventory_id"],
                refreshed["inventory_id"],
            )
            self.assertEqual(system["hardware_context"]["availability"], "partial")
            self.assertEqual(system["api"]["refresh_hardware"], "/v1/hardware/refresh")

    def test_failed_hardware_refresh_does_not_replace_current_inventory(self) -> None:
        class FailedHardwareCoordinator(FakeCoordinator):
            def hardware_inventory(self) -> dict[str, object]:
                return {
                    "gac-1": {
                        "status": "hardware_inventory_failed",
                        "error": "offline",
                    }
                }

        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            current = runtime.refresh_hardware_inventory()
            runtime.coordinator = FailedHardwareCoordinator()

            with self.assertRaisesRegex(ValueError, "failed on every configured node"):
                runtime.refresh_hardware_inventory()

            self.assertEqual(
                runtime.hardware_inventory()["inventory_id"],
                current["inventory_id"],
            )
            runtime.close()

    def test_shipped_catalog_contains_only_current_trace_documents(self) -> None:
        catalog_path = Path(__file__).parents[1] / "examples" / "trace-catalog.example.json"
        catalog = TraceExampleCatalog(catalog_path)

        self.assertGreater(len(catalog), 0)
        for summary in catalog.list():
            example = catalog.get(summary["example_id"])
            expected_sha256 = summary["facts"].get("source_trace_sha256")
            if expected_sha256:
                self.assertEqual(
                    hashlib.sha256(example.trace_path.read_bytes()).hexdigest(),
                    expected_sha256,
                )
            document = example.trace()
            self.assertEqual(document["schema_version"], TRACE_DOCUMENT_SCHEMA_VERSION)
            self.assertIn("canonical_trace", document)
            self.assertNotIn("canonical_graph", document)
            for graph_ref in (
                "operator_execution_graph",
                "runtime_placement_graph",
                "intermediate_result_graph",
            ):
                validate_graph_relation_contracts(graph_ref, document[graph_ref])

    def test_trace_catalog_exposes_real_trace_and_sql_without_copying_artifacts(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace_path = root / "example.json"
            trace_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-document-v5",
                        "document_id": "example",
                    }
                ),
                encoding="utf-8",
            )
            (root / "example.sql").write_text("SELECT 1;\n", encoding="utf-8")
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "query_templates": [
                            {
                                "template_id": "quick-count",
                                "title": "Quick count",
                                "description": "A short read-only query",
                                "sql_path": "example.sql",
                                "category": "regional_reduction",
                                "target_roles": ["gac"],
                                "tags": ["quick"],
                                "expected_behavior": "One aggregate row",
                                "runtime_class": "quick",
                                "recommended": True,
                            }
                        ],
                        "examples": [
                            {
                                "example_id": "small-trace",
                                "title": "Small trace",
                                "description": "Test trace",
                                "trace_path": "example.json",
                                "sql_path": "example.sql",
                                "tags": ["test"],
                                "facts": {"citus_tasks": 4},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            runtime = ControllerRuntime(
                replace(config(root), trace_catalog_file=catalog_path),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )

            examples = runtime.list_examples()
            templates = runtime.list_query_templates()
            trace = runtime.example_trace("small-trace")
            runtime.close()

            self.assertEqual(examples[0]["sql"], "SELECT 1;\n")
            self.assertEqual(examples[0]["facts"]["citus_tasks"], 4)
            self.assertEqual(templates[0]["template_id"], "quick-count")
            self.assertTrue(templates[0]["recommended"])
            self.assertEqual(trace["document_id"], "example")

    def test_trace_catalog_exposes_complete_before_after_pairs(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace_path = root / "example.json"
            trace_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-document-v5",
                        "document_id": "example",
                    }
                ),
                encoding="utf-8",
            )
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "examples": [
                            {
                                "example_id": role,
                                "trace_path": "example.json",
                                "pair_id": "work-mem-change",
                                "pair_title": "Worker work_mem",
                                "pair_role": role,
                            }
                            for role in ("before", "after")
                        ],
                    }
                ),
                encoding="utf-8",
            )

            examples = TraceExampleCatalog(catalog_path).list()

            self.assertEqual([item["pair_role"] for item in examples], ["before", "after"])
            self.assertTrue(all(item["pair_id"] == "work-mem-change" for item in examples))

    def test_catalog_pair_can_be_compared_without_a_declared_action(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for role in ("before", "after"):
                bundle = trace_bundle()
                trace = build_trace_document(bundle)
                (root / f"{role}.json").write_text(
                    json.dumps(trace), encoding="utf-8"
                )
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "examples": [
                            {
                                "example_id": role,
                                "trace_path": f"{role}.json",
                                "pair_id": "negative-control",
                                "pair_title": "Negative control",
                                "pair_role": role,
                            }
                            for role in ("before", "after")
                        ],
                    }
                ),
                encoding="utf-8",
            )
            runtime = ControllerRuntime(
                replace(config(root), trace_catalog_file=catalog_path),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )

            record = runtime.compare_runs(
                {
                    "before_example_id": "before",
                    "after_example_id": "after",
                }
            )
            runtime.close()

            self.assertEqual(record["controller_comparison"]["source_kind"], "example")
            self.assertEqual(
                record["transition_manifest"]["logical_question_id"],
                "negative-control",
            )
            self.assertIsNone(record["transition_manifest"].get("declared_action"))
            self.assertEqual(
                record["account_diff"]["workbench"]["schema"],
                "citracer-diff-workbench-v1",
            )

    def test_catalog_only_controller_never_probes_capture_topology(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "trace.json").write_text(
                json.dumps(build_trace_document(trace_bundle())), encoding="utf-8"
            )
            (root / "catalog.json").write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "examples": [{"example_id": "saved", "trace_path": "trace.json"}],
                    }
                ),
                encoding="utf-8",
            )
            configured = parse_controller_config(
                {
                    "server_id": "catalog",
                    "data_dir": str(root / "data"),
                    "trace_catalog_file": "catalog.json",
                    "live_capture": False,
                },
                base_dir=root,
            )
            runtime = ControllerRuntime(configured)
            try:
                system = runtime.system(include_node_health=True, refresh_targets=True)
                self.assertFalse(system["live_capture"])
                self.assertEqual(system["targets"], [])
                self.assertNotIn("nodes", system)
                self.assertEqual([item["example_id"] for item in runtime.list_examples()], ["saved"])
                with self.assertRaisesRegex(ValueError, "live capture is not configured"):
                    runtime.submit({"target_id": "gac", "sql": "SELECT 1"})
            finally:
                runtime.close()

        with self.assertRaisesRegex(ValueError, "nodes_file"):
            parse_controller_config({"server_id": "live", "data_dir": "/tmp/x", "targets": []})

    def test_archived_raw_output_hash_proves_only_identical_results(self) -> None:
        def compare(before_hash: str, after_hash: str) -> dict[str, object]:
            with TemporaryDirectory() as temporary:
                root = Path(temporary)
                for role, signature in (("before", before_hash), ("after", after_hash)):
                    bundle = trace_bundle()
                    bundle["execution_context"] = {
                        "result_evidence": {
                            "result_sha256": signature,
                            "result_size_bytes": 389,
                            "result_line_count": 10,
                            "comparison_scope": "single_execution_signature_only",
                        }
                    }
                    (root / f"{role}.json").write_text(
                        json.dumps(build_trace_document(bundle)), encoding="utf-8"
                    )
                catalog_path = root / "catalog.json"
                catalog_path.write_text(
                    json.dumps(
                        {
                            "schema_version": "citracer-trace-catalog-v1",
                            "examples": [
                                {"example_id": role, "trace_path": f"{role}.json"}
                                for role in ("before", "after")
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                runtime = ControllerRuntime(
                    replace(config(root), trace_catalog_file=catalog_path),
                    coordinator=FakeCoordinator(),
                    query_executor=FakeExecutor(),
                )
                try:
                    record = runtime.compare_runs(
                        {
                            "before_example_id": "before",
                            "after_example_id": "after",
                            "logical_question_id": "archived-pair",
                        }
                    )
                finally:
                    runtime.close()
                return record["outcome"]["result_contract"]

        identical = compare("a" * 64, "a" * 64)
        self.assertEqual(identical["status"], "equivalent")
        self.assertEqual(identical["rule"], "legacy_raw_output_sha256_v0")

        reordered_or_changed = compare("a" * 64, "b" * 64)
        self.assertEqual(reordered_or_changed["status"], "indeterminate")
        self.assertEqual(
            reordered_or_changed["comparison_status"], "legacy_raw_output_differs"
        )

    def test_system_exposes_target_connection_without_database_credentials(self) -> None:
        class ProbeExecutor(FakeExecutor):
            def probe(self, target: object, *, timeout_seconds: float) -> dict[str, object]:
                return {
                    "status": "ready",
                    "latency_ms": 4.2,
                    "session": {"user": "prof_demo", "database": "analytics"},
                }

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            configured = replace(
                config(root),
                targets=(
                    replace(
                        config(root).targets[0],
                        label="GAC coordinator",
                        description="Global entry point",
                        default=True,
                    ),
                ),
            )
            runtime = ControllerRuntime(
                configured,
                coordinator=FakeCoordinator(),
                query_executor=ProbeExecutor(),
            )
            system = runtime.system(refresh_targets=True)
            runtime.close()

            target = system["targets"][0]
            self.assertEqual(target["connection"]["status"], "ready")
            self.assertEqual(target["connection"]["session"]["user"], "prof_demo")
            self.assertNotIn("password", json.dumps(target).lower())

    def test_completed_runs_can_be_compared_with_controller_derived_result_status(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            run_ids = []
            for label, signature in (("before", "a" * 64), ("after", "a" * 64)):
                request = {
                    "target_id": "gac",
                    "sql": "SELECT count(*) FROM events",
                    "label": label,
                    "query_identity": {"normalized_sql_hash": "same-sql"},
                }
                state = runtime.store.create(request)
                bundle = trace_bundle()
                bundle["trace_token"] = state["run_id"]
                for regional in bundle["regional_plans"]:
                    regional["application_name"] = f"{state['run_id']}-{regional['region']}"
                bundle["execution_context"] = {
                    "query_identity": request["query_identity"],
                    "result_evidence": {
                        "result_sha256": signature,
                        "result_semantics": "scalar",
                        "canonicalization_version": "psql-csv-semantic-v1",
                        "column_type_signature": "b" * 64,
                        "column_type_signature_status": "observed",
                        "null_encoding": "psql_null_marker_v1",
                        "hash_algorithm": "sha256",
                        "verification_strength": "strong",
                    },
                }
                trace = build_trace_document(bundle)
                trace_path = runtime.store.path(state["run_id"]) / "trace"
                trace_path.mkdir(parents=True, exist_ok=True)
                (trace_path / "trace-document.json").write_text(json.dumps(trace), encoding="utf-8")
                runtime.store.update(state["run_id"], status="complete")
                run_ids.append(state["run_id"])

            record = runtime.compare_runs(
                {
                    "before_run_id": run_ids[0],
                    "after_run_id": run_ids[1],
                    "declared_action": {
                        "action_id": "increase-work-mem",
                        "label": "Increase work memory",
                    },
                }
            )
            runtime.close()

            self.assertEqual(
                record["outcome"]["result_contract"]["status"], "equivalent"
            )
            self.assertEqual(
                record["transition_manifest"]["declared_action"]["action_id"],
                "increase-work-mem",
            )
            self.assertTrue(record["controller_comparison"]["result_status_derived_by_controller"])
            artifact = record["controller_comparison"]["artifact_ref"]
            self.assertIn(f"run:{run_ids[1]}:comparisons/", artifact)

    def test_resume_collection_uses_saved_execution_and_never_runs_sql(self) -> None:
        from citracer.agent.cli import capture_id_for_node

        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(config(Path(temporary)), coordinator=FakeCoordinator(),
                                        query_executor=FakeExecutor())
            request = runtime.parse_run_request({"target_id": "gac", "sql": "SELECT 2"})
            state = runtime.store.create(request)
            run_id = state["run_id"]
            directory = runtime.store.path(run_id)
            execution = {"status": "complete", "duration_ms": 12, "result_sha256": "a" * 64}
            execution_file = directory / "execution/execution.json"
            execution_file.write_text(json.dumps(execution))
            capture_file = directory / "capture/state.json"
            capture_file.write_text(json.dumps({"captures": {"gac-1": "another-run"}}))
            runtime.store.update(run_id, status="aborted")
            try:
                with self.assertRaisesRegex(ValueError, "different run"):
                    runtime.resume_collection(run_id)
                capture_file.write_text(json.dumps({"captures": {"gac-1": capture_id_for_node(run_id, "gac-1")}}))
                with patch.object(runtime.query_executor, "execute", side_effect=AssertionError) as sql, patch(
                    "citracer.control.runtime.assemble_trace_bundle", return_value=trace_bundle()
                ):
                    queued = runtime.resume_collection(run_id)
                    self.assertEqual(queued["run_id"], run_id)
                    deadline = time.monotonic() + 5
                    while runtime.status(run_id)["status"] not in {"complete", "failed"} and time.monotonic() < deadline:
                        time.sleep(.01)
                    result = runtime.resume_collection(run_id)
                    self.assertEqual(result["status"], "complete", result.get("error"))
                    self.assertEqual(result["evidence_status"], "complete")
                    self.assertEqual(result["execution"], execution)
                    sql.assert_not_called()
            finally:
                runtime.close()

    def test_run_builds_frontend_views_in_one_sortable_directory(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = ControllerRuntime(
                config(root),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            with patch(
                "citracer.control.runtime.assemble_trace_bundle",
                return_value=trace_bundle(),
            ):
                submitted = runtime.submit(
                    {
                        "target_id": "gac",
                        "label": "count events",
                        "sql": "SELECT count(*) FROM events",
                    }
                )
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    state = runtime.status(submitted["run_id"])
                    if state["status"] in {"complete", "failed"}:
                        break
                    time.sleep(0.01)
                runtime.close()

            self.assertEqual(state["status"], "complete", state.get("error"))
            self.assertEqual(state["evidence_status"], "complete")
            run_dir = runtime.store.path(state["run_id"])
            for relative in (
                "query.sql",
                "execution/execution.json",
                "source/collector-bundle.json.gz",
                "trace/trace-document.json.gz",
                "views/summary.json",
            ):
                self.assertTrue((run_dir / relative).is_file(), relative)
            for absent in (
                "source/collector-bundle.json",
                "trace/trace-document.json",
                "views/trace-document.json",
                "views/diagnosis.json",
                "views/execution-account.json",
                "views/operator-graph.json",
                "views/placement-graph.json",
                "views/timeline.json",
                "views/plan-templates.json",
                "views/distributed-stages.json",
                "views/intermediate-results.json",
                "views/canonical-snapshot.json",
                "views/context-snapshot.json",
                "views/evidence-ledger.json",
                "views/diagnostic-metrics.json",
                "views/metrics.json",
            ):
                self.assertFalse((run_dir / absent).exists(), absent)
            summary = json.loads((run_dir / "views/summary.json").read_text())
            self.assertGreater(summary["graph_counts"]["operator_nodes"], 0)
            self.assertIn("critical_path", summary["timeline"])
            self.assertGreaterEqual(summary["diagnosis"]["finding_count"], 1)
            self.assertEqual(
                summary["execution_account"]["account_id"],
                runtime.view(state["run_id"], "execution-account")["account_id"],
            )
            self.assertGreaterEqual(summary["plan_templates"]["template_count"], 1)

            # Views are projections of the stored trace; removing views/ must
            # not lose any view the API can serve, nor re-materialize giant views.
            import shutil

            shutil.rmtree(run_dir / "views")
            self.assertEqual(runtime.view(state["run_id"], "summary"), summary)
            self.assertFalse((run_dir / "views/trace-document.json").exists())
            index = json.loads((run_dir / "artifact-index.json").read_text())
            self.assertEqual(
                index["entry_points"]["collector_bundle"],
                "source/collector-bundle.json.gz",
            )
            self.assertEqual(
                index["entry_points"]["trace_document"],
                "trace/trace-document.json.gz",
            )
            self.assertEqual(index["views"], {"summary": "views/summary.json"})
            self.assertNotIn("artifacts", index)

    def test_lossy_capture_is_reported_as_partial_evidence(self) -> None:
        trace = {
            "validation": {"complete": True},
            "capture_context": {
                "instrumentation": {
                    "capture_quality": {
                        "status": "partial",
                        "hook_loss_nodes": ["eu-worker-1"],
                    }
                }
            },
        }

        self.assertEqual(trace_evidence_status(trace), "partial")

    def test_only_one_cluster_capture_may_run_at_a_time(self) -> None:
        with TemporaryDirectory() as temporary:
            raw = {
                "server_id": "controller-1",
                "data_dir": str(Path(temporary) / "data"),
                "nodes_file": str(Path(temporary) / "nodes.json"),
                "max_concurrent_runs": 2,
                "targets": [{"target_id": "gac", "node_id": "gac-1", "database": "analytics"}],
            }
            with self.assertRaisesRegex(ValueError, "must be 1"):
                parse_controller_config(raw)

    def test_required_hook_readiness_fails_before_capture_start(self) -> None:
        class UnreadyCoordinator(FakeCoordinator):
            def health(self) -> dict[str, object]:
                return {
                    "gac-1": {
                        "node": {"node_role": "gac"},
                        "hook_capture": {"available": False},
                    }
                }

        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=UnreadyCoordinator(),
                query_executor=FakeExecutor(),
            )
            submitted = runtime.submit(
                {"target_id": "gac", "label": "not ready", "sql": "SELECT 1"}
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                state = runtime.status(submitted["run_id"])
                if state["status"] == "failed":
                    break
                time.sleep(0.01)
            runtime.close()

        self.assertEqual(state["status"], "failed")
        self.assertIn("hook capture is unavailable", state["error"])

    def test_capture_ttl_limit_is_checked_before_node_capture_start(self) -> None:
        class ShortTTLCoordinator(FakeCoordinator):
            def health(self) -> dict[str, object]:
                result = super().health()
                for status in result.values():
                    status["limits"] = {"max_capture_seconds": 30}
                return result

            def start(self, requests: dict[str, dict[str, object]]) -> dict[str, object]:
                raise AssertionError("capture start must not be attempted")

        with TemporaryDirectory() as temporary:
            runtime = ControllerRuntime(
                config(Path(temporary)),
                coordinator=ShortTTLCoordinator(),
                query_executor=FakeExecutor(),
            )
            submitted = runtime.submit(
                {
                    "target_id": "gac",
                    "sql": "SELECT 1",
                    "timeout_seconds": 10,
                }
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                state = runtime.status(submitted["run_id"])
                if state["status"] in {"complete", "failed"}:
                    break
                time.sleep(0.01)
            runtime.close()

            self.assertEqual(state["status"], "failed")
            self.assertIn("exceeds the advertised node limit", state["error"])


class ControllerHTTPTest(unittest.TestCase):
    def test_health_is_public_and_reports_when_authentication_is_required(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = ControllerRuntime(
                replace(
                    config(root),
                    bind_host="127.0.0.1",
                    port=0,
                    auth_required=True,
                ),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            server = ControllerHTTPServer(runtime, "secret")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                with urllib.request.urlopen(base + "/v1/health", timeout=2) as response:
                    health = json.loads(response.read())
                self.assertTrue(health["auth_required"])
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + "/v1/system", timeout=2)
                self.assertEqual(caught.exception.code, 401)
                caught.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                runtime.close()
                thread.join(timeout=2)

    def test_submit_wait_and_frontend_view_api(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = ControllerRuntime(
                replace(config(root), bind_host="127.0.0.1", port=0),
                coordinator=FakeCoordinator(),
                query_executor=FakeExecutor(),
            )
            server = ControllerHTTPServer(runtime, None)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                request = urllib.request.Request(
                    base + "/v1/runs",
                    data=json.dumps(
                        {
                            "target_id": "gac",
                            "label": "API count",
                            "sql": "SELECT count(*) FROM events",
                        }
                    ).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with patch(
                    "citracer.control.runtime.assemble_trace_bundle",
                    return_value=trace_bundle(),
                ):
                    with urllib.request.urlopen(request, timeout=2) as response:
                        submitted = json.loads(response.read())
                    state = submitted
                    deadline = time.monotonic() + 5
                    while state["status"] not in {"complete", "failed"}:
                        if time.monotonic() >= deadline:
                            self.fail("controller API run did not finish")
                        with urllib.request.urlopen(
                            base
                            + f"/v1/runs/{submitted['run_id']}/wait"
                            + f"?after_revision={state['revision']}&timeout_seconds=1",
                            timeout=2,
                        ) as response:
                            state = json.loads(response.read())
                    self.assertEqual(state["status"], "complete", state.get("error"))
                    with urllib.request.urlopen(
                        base + f"/v1/runs/{submitted['run_id']}/views/operator-graph",
                        timeout=2,
                    ) as response:
                        graph = json.loads(response.read())
                    self.assertGreater(len(graph["nodes"]), 0)
                    delete = urllib.request.Request(
                        base + f"/v1/runs/{submitted['run_id']}", method="DELETE"
                    )
                    with urllib.request.urlopen(delete, timeout=2) as response:
                        deleted = json.loads(response.read())
                    self.assertEqual(deleted["status"], "deleted")
                    with self.assertRaises(urllib.error.HTTPError) as missing:
                        urllib.request.urlopen(
                            base + f"/v1/runs/{submitted['run_id']}", timeout=2
                        )
                    self.assertEqual(missing.exception.code, 404)
                    missing.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                runtime.close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
