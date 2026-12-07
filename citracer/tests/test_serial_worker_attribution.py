from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from citracer.reconstruction.logical import build_logical_graph
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


def timing(start, boot):
    return dict(
        source="postgres_executor_segments", scope="executor_run_and_finish",
        clock="clock_monotonic", clock_boot_id=boot, clock_namespace="time:1",
        complete=True, dropped_segment_count=0, call_count=2,
        segments=[
            dict(kind="run", status="completed", call_index=1,
                 start_monotonic_ns=start, end_monotonic_ns=start + 10),
            # Cursor cleanup can occur after another statement's Run.
            dict(kind="finish", status="completed", call_index=2,
                 start_monotonic_ns=start + 1000, end_monotonic_ns=start + 1010),
        ],
    )


def repeated_bundle(count=2):
    bundle = trace_bundle()
    quality = dict(status="complete", requested_node_count=3, collected_node_count=3)
    for key in (
        "auto_explain_fallback_nodes", "capture_window_stop_failure_nodes",
        "classification_invariant_failure_nodes", "collection_failure_nodes",
        "hook_loss_nodes", "hook_loss_unknown_nodes", "invalid_event_nodes",
        "undrained_hook_queue_nodes",
    ):
        quality[key] = []
    bundle["instrumentation"] = {"capture_quality": quality}
    bundle["gac_plan"]["Plan"]["Node Type"] = "Append"
    branches = bundle["gac_plan"]["Plan"]["Plans"]
    branches.extend(deepcopy(branches[0]) for _ in range(count - 1))
    regions = bundle["regional_plans"]
    regions.extend(deepcopy(regions[0]) for _ in range(count - 1))
    for index, (branch, region) in enumerate(zip(branches, regions), 1):
        branch["Citracer Cursor Number"] = index
        region.update(
            fdw_cursor_number=index, backend_lineage_id="regional-backend",
            backend_statement_sequence=index, parent_link_status="explicit_root",
            regional_statement_instance_id=f"regional-statement-{index}",
            global_pid_correlation_method="direct_citus_backend_gpid",
            executor_timing=timing(index * 100, "regional-boot"),
        )
    originals = bundle["worker_actual_plans"]
    bundle["worker_actual_plans"] = []
    for ordinal, original in enumerate(originals):
        for index in range(1, count + 1):
            worker = deepcopy(original)
            worker.update(
                backend_lineage_id=f"worker-backend-{ordinal}",
                backend_statement_sequence=index * 3,
                executor_timing=timing(index * 100 + 90000, f"worker-boot-{ordinal}"),
            )
            bundle["worker_actual_plans"].append(worker)
    return bundle


class SerialWorkerAttributionTests(unittest.TestCase):
    def assert_grouped(self, bundle):
        graph = build_logical_graph(bundle)
        relations = [edge["relation"] for edge in graph["edges"]]
        self.assertEqual(relations.count("group_scoped_worker_execution"), 4)
        self.assertNotIn("actual_worker_execution", relations)

    def test_serial_runs_resolve_each_worker_once_despite_delayed_finish(self):
        graph = build_logical_graph(repeated_bundle())
        nodes = {node["id"]: node for node in graph["nodes"]}
        edges = [edge for edge in graph["edges"] if edge["relation"] == "actual_worker_execution"]
        self.assertEqual(len(edges), 4)
        self.assertEqual(len({edge["target"] for edge in edges}), 4)
        self.assertFalse(any(node["kind"] == "regional_execution_group" for node in nodes.values()))
        for edge in edges:
            evidence = edge["attributes"]["candidate_refinement"]
            self.assertEqual(edge["attributes"]["correlation_method"],
                             "serialized_executor_calls_and_backend_order")
            self.assertEqual(evidence["identity_basis"],
                             "inferred_serial_occurrence_not_propagated_statement_id")
            self.assertEqual(evidence["worker_backend_statement_sequence"],
                             3 * evidence["regional_backend_statement_sequence"])
            self.assertEqual(nodes[edge["source"]]["attributes"]["regional_backend_statement_sequence"],
                             evidence["regional_backend_statement_sequence"])

    def test_input_order_does_not_change_result(self):
        bundle = repeated_bundle()
        graph = build_logical_graph(bundle)
        bundle["regional_plans"].reverse()
        bundle["worker_actual_plans"].reverse()
        self.assertEqual(graph, build_logical_graph(bundle))

    def test_full_document_reports_individual_coverage(self):
        document = build_trace_document(repeated_bundle())
        coverage = document["operator_execution_graph"]["coverage"]["actual_worker_plans"]
        self.assertEqual(coverage["matched_tasks"], 4)
        self.assertEqual(coverage["missing_tasks"], 0)
        self.assertEqual(coverage["ambiguous"], 0)
        self.assertNotEqual(document["evidence_coverage"]["identity"]["attribution_status"],
                            "bounded_to_equivalent_execution_group")

    def test_schema_accepts_grouped_snapshot_and_ledger_statuses(self):
        bundle = repeated_bundle()
        bundle["instrumentation"].pop("capture_quality")
        doc = build_trace_document(bundle)
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "trace-document.schema.json"
        properties = json.loads(schema_path.read_text())["properties"]
        quality = properties["canonical_snapshot"]["properties"]["quality"]["properties"]
        entries = properties["evidence_ledger"]["properties"]["entries"]["items"]["properties"]
        status = doc["canonical_snapshot"]["quality"]["status"]
        self.assertEqual(status, "bounded")
        self.assertIn(status, quality["status"]["enum"])
        ledger_statuses = {entry["status"] for entry in doc["evidence_ledger"]["entries"]}
        self.assertIn("associated", ledger_statuses)
        self.assertTrue(ledger_statuses.issubset(entries["status"]["enum"]))

    def test_missing_partial_or_inconsistent_capture_quality_keeps_group(self):
        for case in ("absent", "status", "loss", "missing_field", "count"):
            with self.subTest(case=case):
                bundle = repeated_bundle()
                quality = bundle["instrumentation"]["capture_quality"]
                if case == "absent":
                    bundle.pop("instrumentation")
                elif case == "status":
                    quality["status"] = "partial"
                elif case == "loss":
                    quality["hook_loss_nodes"] = ["worker"]
                elif case == "missing_field":
                    quality.pop("hook_loss_unknown_nodes")
                else:
                    quality["collected_node_count"] = 2
                self.assert_grouped(bundle)

    def test_bad_executor_evidence_keeps_whole_group(self):
        for role in ("regional_plans", "worker_actual_plans"):
            for case in ("missing", "estimated", "partial", "dropped", "count", "multi_run",
                         "failed", "negative", "boolean", "index", "clock", "finish"):
                with self.subTest(role=role, case=case):
                    bundle = repeated_bundle()
                    record = bundle[role][0]
                    event = record["executor_timing"]
                    if case == "missing":
                        record.pop("executor_timing")
                    elif case == "estimated":
                        event["source"] = "derived_hook_interval"
                    elif case == "partial":
                        event["complete"] = False
                    elif case == "dropped":
                        event["dropped_segment_count"] = 1
                    elif case == "count":
                        event["call_count"] = 3
                    elif case == "multi_run":
                        event["segments"][1]["kind"] = "run"
                    elif case == "failed":
                        event["segments"][0]["status"] = "error"
                    elif case == "negative":
                        event["segments"][0]["end_monotonic_ns"] = -1
                    elif case == "boolean":
                        event["segments"][0]["start_monotonic_ns"] = True
                    elif case == "index":
                        event["segments"][1]["call_index"] = 3
                    elif case == "clock":
                        event["clock_boot_id"] = "another-boot"
                    else:
                        event["segments"][1]["start_monotonic_ns"] = 1
                    self.assert_grouped(bundle)

    def test_reverse_or_overlapping_run_order_keeps_group(self):
        for role in ("regional_plans", "worker_actual_plans"):
            for start in (10, 105 if role == "regional_plans" else 90105):
                with self.subTest(role=role, start=start):
                    bundle = repeated_bundle()
                    event = bundle[role][1]["executor_timing"]
                    event["segments"][0].update(start_monotonic_ns=start, end_monotonic_ns=start + 10)
                    self.assert_grouped(bundle)

    def test_multifetch_serial_branches_with_independent_worker_connections(self):
        for count in (2, 3):
            bundle = repeated_bundle(count)
            for region in bundle["regional_plans"]:
                event = region["executor_timing"]
                first, finish = event["segments"]
                event.update(call_count=3, segments=[
                    first, dict(first, call_index=2,
                                start_monotonic_ns=first["end_monotonic_ns"] + 5,
                                end_monotonic_ns=first["end_monotonic_ns"] + 20),
                    dict(finish, call_index=3),
                ])
            for worker in bundle["worker_actual_plans"]:
                occurrence = worker["backend_statement_sequence"] // 3
                worker.update(backend_statement_sequence=1,
                              backend_lineage_id=f"{worker['worker_host']}-connection-{occurrence}",
                              worker_pid=str(1000 + occurrence))
            bundle["worker_actual_plans"].reverse()
            graph = build_logical_graph(bundle)
            nodes = {node["id"]: node["attributes"] for node in graph["nodes"]}
            edges = [e for e in graph["edges"] if e["relation"] == "actual_worker_execution"]
            self.assertEqual(len(edges), 2 * count)
            self.assertEqual(len({e["source"] for e in edges}), len(edges))
            self.assertEqual(len({e["target"] for e in edges}), len(edges))
            for edge in edges:
                ordinal = nodes[edge["source"]]["regional_backend_statement_sequence"]
                self.assertEqual(nodes[edge["target"]]["worker_pid"], str(1000 + ordinal))
                evidence = edge["attributes"]["candidate_refinement"]
                self.assertEqual(evidence["regional_last_executor_run"]["call_index"], 2)

    def test_interleaved_fetches_keep_group(self):
        bundle = repeated_bundle()
        timing = bundle["regional_plans"][0]["executor_timing"]
        first, finish = timing["segments"]
        timing.update(call_count=3, segments=[
            first, dict(first, call_index=2, start_monotonic_ns=240, end_monotonic_ns=250),
            dict(finish, call_index=3),
        ])
        self.assert_grouped(bundle)

    def test_worker_connections_require_one_host_clock_and_serial_runs(self):
        for case in ("host", "namespace", "boot", "overlap"):
            with self.subTest(case=case):
                bundle = repeated_bundle()
                worker = bundle["worker_actual_plans"][1]
                worker["backend_lineage_id"] = "another-connection"
                event = worker["executor_timing"]
                if case == "host":
                    worker["worker_host"] = "another-machine"
                elif case == "overlap":
                    event["segments"][0]["start_monotonic_ns"] = 90105
                else:
                    event["clock_namespace" if case == "namespace" else "clock_boot_id"] = "other"
                self.assert_grouped(bundle)

    def test_nested_regional_statement_keeps_group(self):
        bundle = repeated_bundle()
        bundle["regional_plans"][1]["parent_link_status"] = "captured_parent"
        self.assert_grouped(bundle)

    def test_no_partial_refinement_when_one_task_lacks_evidence(self):
        bundle = repeated_bundle()
        bundle["worker_actual_plans"][-1].pop("executor_timing")
        self.assert_grouped(bundle)


if __name__ == "__main__":
    unittest.main()
