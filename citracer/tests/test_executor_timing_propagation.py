from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from citracer.agent.assemble import assemble_trace_bundle
from citracer.agent.collectors import CollectorContext, PostgresHookEventCollector
from citracer.agent.config import NodeAgentConfig
from citracer.analysis.trace_ir import build_tir
from citracer.control.execution import normalize_session_settings, session_sql
from citracer.core.evidence import OutputPolicy
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle
from tests.test_agent import hook_event, lifecycle_event, write_distributed_capture


CARRIED_FIELDS = (
    "schema_version",
    "source",
    "executor_timing",
    "parent_link_status",
    "backend_started_at_unix",
    "backend_statement_sequence",
    "parent_backend_statement_sequence",
)
EXECUTION_ROLES = (
    ("regional_plans", "regional_execution", "coordinator_pid"),
    ("worker_actual_plans", "worker_execution", "worker_pid"),
    ("coordinator_task_plans", "coordinator_task_execution", "coordinator_pid"),
)


def executor_timing(*, complete: bool = True, aborted: bool = False) -> dict:
    # Separate epochs and large integer counters catch rewriting and precision loss.
    segments = [
        {
            "call_index": index,
            "kind": kind,
            "started_at_unix": 2000.0 + index,
            "finished_at_unix": 2000.125 + index,
            "start_monotonic_ns": 2**54 + index * 125000000 + 1,
            "end_monotonic_ns": 2**54 + (index + 1) * 125000000 + 1,
            "start_boundary_uncertainty_ms": 0.001,
            "end_boundary_uncertainty_ms": 0.003,
            "status": "aborted" if aborted and index == 3 else "completed",
        }
        for index, kind in enumerate(("run", "run", "finish"), start=1)
    ]
    return {
        "schema_version": 1,
        "source": "postgres_executor_segments",
        "scope": "executor_run_and_finish",
        "clock": "clock_monotonic",
        "segments": segments,
        "call_count": 3 if complete else 5,
        "dropped_segment_count": 0 if complete else 2,
        "complete": complete,
        "opaque_extension": {"retained": [None, False, {"value": "unchanged"}]},
    }


def capture_events(*, plan_schema: int = 9, lifecycle_schema: int = 2) -> dict:
    fixture = trace_bundle()
    regional_plan = {
        **fixture["regional_plans"][0]["plan"],
        "Query Text": "DECLARE c1 CURSOR FOR "
        + fixture["regional_plans"][0]["source_remote_sql"],
    }
    plans = [
        ("gac-1", "gac", 8000, fixture["gac_plan"], 0),
        ("eu-coord", "coordinator", 5001, regional_plan, 0),
        (
            "eu-coord", "coordinator", 5002,
            {**fixture["worker_actual_plans"][0]["plan"], "Query Text": "SELECT 1"}, 1,
        ),
        *[
            (
                record["worker_host"], "worker", int(record["worker_pid"]),
                {**record["plan"], "Query Text": record["query_text"]}, 1,
            )
            for record in fixture["worker_actual_plans"]
        ],
    ]
    nodes = {}
    for node_id, role, pid, plan, nesting in plans:
        identity = {
            "node_id": node_id,
            "node_role": role,
            "logical_region": "global" if role == "gac" else "eu",
        }
        if role == "worker":
            identity["database_endpoint"] = fixture["worker_actual_plans"][
                pid - 7101
            ]["worker_endpoint"]
        event = {
            **hook_event(pid, 1001),
            **identity,
            "schema_version": plan_schema,
            "trace_id": "trace-a",
            "application_name": "trace-a" if nesting == 0 else "citus_internal gpid=1001",
            "citus_backend_global_pid": 1001,
            "global_pid_source": "pg_catalog.citus_backend_gpid",
            "global_pid_consistent": True,
            "nesting_level": nesting,
            "backend_statement_sequence": 17,
            "parent_backend_statement_sequence": 16 if nesting else None,
        }
        if plan_schema == 1:
            event["plan"] = plan
        else:
            event.pop("plan")
            event["plan_format"] = "postgres_explain_json"
            event["plan_payload"] = json.dumps([plan])
        if plan_schema == 9:
            event["parent_link_status"] = (
                "incomplete" if pid == 5002 else "captured_parent" if nesting else "explicit_root"
            )
            event["executor_timing"] = executor_timing(complete=pid != 5002)
        nodes.setdefault(node_id, (identity, []))[1].append(event)

    for status in ("started", "completed", "aborted"):
        event = {**lifecycle_event(7101, status), "schema_version": lifecycle_schema}
        if lifecycle_schema == 2:
            timing = executor_timing(complete=status == "completed", aborted=status == "aborted")
            if status == "started":
                timing.update(segments=[], call_count=0, dropped_segment_count=0)
            event.update(
                backend_started_at_unix=90.007101,
                parent_link_status="explicit_root",
                executor_timing=timing,
            )
        nodes["eu-worker-1"][1].append(event)
    return nodes


def collect_events(root: Path, nodes: dict) -> dict:
    write_distributed_capture(
        root, {node_id: (identity, []) for node_id, (identity, _) in nodes.items()}
    )
    payloads = {}
    for node_id, (identity, events) in nodes.items():
        source = root / "hook-spools" / node_id
        source.mkdir(parents=True)
        capture_dir = root / node_id / f"capture-{node_id}"
        config = NodeAgentConfig(
            **{key: identity[key] for key in ("node_id", "node_role", "logical_region")},
            spool_dir=root / "spool",
            auth_required=False,
            enabled_collectors=frozenset({"postgres_hook_events"}),
            postgres_hook_spool_dir=source,
        )
        running = PostgresHookEventCollector().start(
            CollectorContext(config, f"capture-{node_id}", ("trace-a",), capture_dir),
            {"mode": "all", "flush_wait_seconds": 0},
        )
        (source / "citracer-batch-test.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
        )
        running.stop()
        payloads[node_id] = json.loads(
            (capture_dir / "postgres-hook-events.json").read_text(encoding="utf-8")
        )
    return payloads


class ExecutorTimingPropagationTest(unittest.TestCase):
    def assert_carried(self, actual: dict, event: dict) -> None:
        for key in CARRIED_FIELDS:
            self.assertIn(key, actual)
            self.assertEqual(actual[key], event.get(key), key)

    def check_pipeline(self, root: Path, nodes: dict) -> tuple[dict, dict]:
        original = copy.deepcopy(nodes)
        payloads = collect_events(root, nodes)
        for node_id, (_, events) in nodes.items():
            payload = payloads[node_id]
            self.assertEqual(payload["event_classification"]["invalid_record_count"], 0)
            self.assertEqual(payload["event_classification"]["rejected_as_foreign"], 0)
            for source, key in (
                ("postgres_executor_hook", "documents"),
                ("postgres_executor_lifecycle", "lifecycle_events"),
            ):
                expected = [event for event in events if event["source"] == source]
                self.assertEqual(len(payload[key]), len(expected))
                for decoded, event in zip(payload[key], expected, strict=True):
                    self.assert_carried(decoded, event)
                    self.assertEqual(decoded["started_at_unix"], event["started_at_unix"])
                    if key == "documents":
                        self.assertEqual(decoded["completed_at_unix"], event["finished_at_unix"])
                        self.assertEqual(decoded["duration_ms"], event["duration_ms"])
                        self.assertEqual(
                            decoded["timing_source"], "postgres_executor_hook_interval"
                        )

        bundle = assemble_trace_bundle(root, trace_token="trace-a")
        document = json.loads(json.dumps(build_trace_document(bundle)))
        gac_event = next(event for _, events in nodes.values() for event in events
                         if event.get("node_role") == "gac" and event.get("nesting_level") == 0
                         and event.get("trace_id") == "trace-a")
        gac_owner = next(n for n in document["operator_execution_graph"]["nodes"]
                         if n["kind"] == "trace")
        self.assertIn("executor_timing", bundle)
        self.assertEqual(bundle["executor_timing"], gac_event.get("executor_timing"))
        self.assertIn("executor_timing", gac_owner["attributes"])
        self.assertEqual(gac_owner["attributes"]["executor_timing"], gac_event.get("executor_timing"))
        self.assertEqual(bundle["query_timing"]["gac_duration_ms"], gac_event["duration_ms"])
        self.assertEqual(gac_owner["attributes"]["duration_ms"], gac_event["duration_ms"])
        by_pid = {
            str(event["backend_pid"]): event
            for _, events in nodes.values()
            for event in events
            if event["source"] == "postgres_executor_hook"
        }
        for field, kind, pid_key in EXECUTION_ROLES:
            graph_records = [
                node["attributes"] for node in document["operator_execution_graph"]["nodes"]
                if node["kind"] == kind
            ]
            self.assertTrue(bundle[field], field)
            self.assertEqual(len(graph_records), len(bundle[field]))
            for record in [*bundle[field], *graph_records]:
                event = by_pid[record[pid_key]]
                self.assert_carried(record, event)
                self.assertEqual(record["started_at_unix"], event["started_at_unix"])
                self.assertEqual(record["finished_at_unix"], event["finished_at_unix"])
                self.assertEqual(record["duration_ms"], event["duration_ms"])
                self.assertEqual(record["timing_source"], "postgres_executor_hook_interval")
        self.assertEqual(nodes, original)
        return bundle, document

    def test_schema9_payload_survives_all_execution_roles(self) -> None:
        with TemporaryDirectory() as temporary:
            self.check_pipeline(Path(temporary), capture_events())

    def test_gac_segments_survive_serialized_compact_full_and_tir(self) -> None:
        with TemporaryDirectory() as temporary:
            bundle, _ = self.check_pipeline(Path(temporary), capture_events())
            original = copy.deepcopy(bundle)
            expected = executor_timing()
            for level in ("compact", "full"):
                with self.subTest(level=level):
                    document = json.loads(json.dumps(build_trace_document(
                        json.loads(json.dumps(bundle)), output_policy=OutputPolicy(detail_level=level))))
                    graph = document["operator_execution_graph"]
                    owner = next(n for n in graph["nodes"] if n["kind"] == "trace")
                    self.assertEqual(owner["attributes"]["executor_timing"], expected)
                    self.assertTrue(any(e["source"] == owner["id"] and e["relation"] == "gac_plan"
                                        for e in graph["edges"]))
                    self.assertTrue(all("executor_timing" not in n["attributes"]
                                        for n in graph["nodes"] if n["kind"] == "gac_operator"))
                    tables = build_tir(document)
                    intervals = [r for r in tables["intervals"] if r["statement_id"] == owner["id"]]
                    self.assertEqual(len(intervals), len(expected["segments"]))
                    for row, segment in zip(intervals, expected["segments"], strict=True):
                        self.assertEqual({k: row[k] for k in segment}, segment)
                        self.assertEqual(row["source"], expected["source"])
                        self.assertEqual(row["complete"], expected["complete"])
            self.assertEqual(bundle, original)

    def test_gac_uses_selected_root_not_nested_or_foreign_document(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            payloads = collect_events(root, capture_events())
            root_doc = payloads["gac-1"]["documents"][0]
            nested = copy.deepcopy(root_doc)
            nested.update(nesting_level=1, backend_statement_sequence=99,
                          executor_timing={"segments": [], "complete": False, "source": "nested"})
            foreign = copy.deepcopy(root_doc)
            foreign.update(application_name="another-query", trace_id="another-query",
                           executor_timing={"source": "foreign"})
            payloads["gac-1"]["documents"].extend([nested, foreign])
            path = root / "gac-1/capture-gac-1/postgres-hook-events.json"
            path.write_text(json.dumps(payloads["gac-1"]))
            bundle = assemble_trace_bundle(root, trace_token="trace-a")
            self.assertEqual(bundle["executor_timing"], root_doc["executor_timing"])
            payloads["gac-1"]["documents"].append(copy.deepcopy(root_doc))
            path.write_text(json.dumps(payloads["gac-1"]))
            with self.assertRaisesRegex(ValueError, "exactly one root GAC statement"):
                assemble_trace_bundle(root, trace_token="trace-a")

    def test_legacy_gac_does_not_borrow_segments_from_context_or_lifecycle(self) -> None:
        bundle = trace_bundle()
        bundle.pop("executor_timing", None)
        bundle["execution_context"] = {"executor_timing": executor_timing()}
        bundle["executor_lifecycle"] = {"gac-1": [{"executor_timing": executor_timing()}]}
        document = build_trace_document(bundle)
        owner = next(n for n in document["operator_execution_graph"]["nodes"] if n["kind"] == "trace")
        self.assertIsNone(owner["attributes"]["executor_timing"])
        self.assertFalse([r for r in build_tir(document)["intervals"] if r["statement_id"] == owner["id"]])

    def test_lifecycle_schema2_partial_payload_survives_capture_context(self) -> None:
        with TemporaryDirectory() as temporary:
            nodes = capture_events()
            bundle, document = self.check_pipeline(Path(temporary), nodes)
            expected = [
                event for event in nodes["eu-worker-1"][1]
                if event["source"] == "postgres_executor_lifecycle"
            ]
            for context in (bundle, document["capture_context"]):
                events = context["executor_lifecycle"]["eu-worker-1"]
                self.assertEqual(len(events), 3)
                for actual, event in zip(events, expected, strict=True):
                    self.assert_carried(actual, event)
                    for key in ("status", "reason", "started_at_unix", "observed_at_unix"):
                        self.assertEqual(actual[key], event[key])

    def test_legacy_events_remain_compatible_without_independent_timing(self) -> None:
        for version in (1, 8):
            with self.subTest(schema_version=version), TemporaryDirectory() as temporary:
                nodes = capture_events(plan_schema=version, lifecycle_schema=1)
                _, document = self.check_pipeline(Path(temporary), nodes)
                for event in document["capture_context"]["executor_lifecycle"]["eu-worker-1"]:
                    self.assertEqual(event["schema_version"], 1)
                    self.assertEqual(event["source"], "postgres_executor_lifecycle")
                    for key in ("executor_timing", "parent_link_status", "backend_started_at_unix"):
                        self.assertIsNone(event[key])

    def test_schema9_opt_out_does_not_infer_executor_timing(self) -> None:
        for omitted in (True, False):
            with self.subTest(omitted=omitted), TemporaryDirectory() as temporary:
                nodes = capture_events()
                for _, events in nodes.values():
                    for event in events:
                        if omitted:
                            event.pop("executor_timing")
                        else:
                            event["executor_timing"] = None
                _, document = self.check_pipeline(Path(temporary), nodes)
                for event in document["capture_context"]["executor_lifecycle"]["eu-worker-1"]:
                    self.assertIsNone(event["executor_timing"])

    def test_incomplete_and_clock_error_payloads_are_carried_without_inference(self) -> None:
        for status in ("incomplete", "clock_error"):
            with self.subTest(status=status), TemporaryDirectory() as temporary:
                nodes = capture_events()
                for _, events in nodes.values():
                    for event in events:
                        timing = event["executor_timing"]
                        timing["complete"] = False
                        for segment in timing["segments"]:
                            segment.update(
                                status=status,
                                finished_at_unix=None,
                                end_monotonic_ns=None,
                                end_boundary_uncertainty_ms=None,
                            )
                _, document = self.check_pipeline(Path(temporary), nodes)
                lifecycle = document["capture_context"]["executor_lifecycle"]["eu-worker-1"]
                expected = [
                    event for event in nodes["eu-worker-1"][1]
                    if event["source"] == "postgres_executor_lifecycle"
                ]
                for actual, event in zip(lifecycle, expected, strict=True):
                    self.assert_carried(actual, event)

    def test_executor_segment_setting_inherits_server_default_and_allows_override(self) -> None:
        setting = "citracer.capture_executor_segments"
        arguments = {"trace_id": "trace-a", "timeout_seconds": 1, "read_only": True}
        self.assertEqual(normalize_session_settings(None), {})
        self.assertNotIn(setting, session_sql("SELECT 1", **arguments))
        for value in ("on", "off"):
            settings = {setting: value}
            self.assertEqual(normalize_session_settings(settings), settings)
            self.assertIn(
                f"SET LOCAL {setting} = '{value}';",
                session_sql("SELECT 1", session_settings=settings, **arguments),
            )
        with self.assertRaisesRegex(ValueError, "not allowlisted"):
            normalize_session_settings({"citracer.unrelated_setting": "on"})

    def test_extension_enables_segments_by_default(self) -> None:
        source = (Path(__file__).parents[1] / "extensions/citracer_pg/src/config.c").read_text()
        self.assertIn("bool citracer_capture_executor_segments = true;", source)
        definition = source.split('DefineCustomBoolVariable("citracer.capture_executor_segments"', 1)[1].split("DefineCustomBoolVariable", 1)[0]
        self.assertIn("true, PGC_SUSET", definition)
        capabilities = (Path(__file__).parents[1] / "extensions/citracer_pg/src/citracer_pg.c").read_text()
        self.assertIn(r'\"executor_segments_opt_in\":false', capabilities)

    def test_schemas_keep_executor_timing_opaque(self) -> None:
        schema_dir = Path(__file__).parents[1] / "schemas"
        for filename, version in (
            ("postgres-plan-event.schema.json", 9),
            ("postgres-executor-lifecycle-event.schema.json", 2),
        ):
            with self.subTest(schema=filename):
                schema = json.loads((schema_dir / filename).read_text(encoding="utf-8"))
                properties = schema["properties"]
                self.assertEqual(properties["schema_version"], {"const": version})
                self.assertEqual(properties["executor_timing"]["type"], ["object", "null"])
                self.assertNotIn("properties", properties["executor_timing"])
                self.assertNotIn("required", properties["executor_timing"])
                self.assertEqual(properties["backend_started_at_unix"], {"type": "number"})
                self.assertEqual(
                    properties["parent_link_status"]["enum"],
                    ["explicit_root", "captured_parent", "incomplete"],
                )
