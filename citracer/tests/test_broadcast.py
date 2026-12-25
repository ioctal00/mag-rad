import copy
import gzip
import json
import os
import re
import unittest
from pathlib import Path

import jsonschema

from citracer.reconstruction.broadcast import (
    broadcast_copy_summary,
    broadcast_evidence,
    reader_file_measurement,
)

ROOT = Path(__file__).resolve().parents[1]


def observation(results, *, reason=None, availability=None, transaction=True):
    observed = [item for item in results if item.get("file_bytes") is not None]
    return {
        "kind": "citus_broadcast_read",
        "measurement_kind": "observed",
        "byte_semantics": "citus_broadcast_result_file_bytes_at_reader",
        "bytes_source": "target_intermediate_file_stat",
        "bytes_availability": availability
        or ("observed" if len(observed) == len(results) and results else "missing"),
        "reason_code": reason,
        "initiator_node_identifier": 7 if transaction else None,
        "transaction_number": 42 if transaction else None,
        "dropped_result_count": 0,
        "results": results,
    }


def graph_with_readers(readers, *, send_to=2):
    """One regional subplan broadcast plus readers: (execution kind, host, id, observation)."""
    nodes = [
        {"id": "regional", "kind": "regional_execution",
         "attributes": {"region": "eu", "global_pid": "1"}},
        {"id": "plan", "kind": "regional_operator", "attributes": {"properties": {
            "Node Type": "Custom Scan", "Distributed Query": {"Subplans": [
                {"Intermediate Data Size": "110 bytes",
                 "Result destination": f"Send to {send_to} nodes"},
                {"Intermediate Data Size": "14 bytes", "Result destination": "Write locally"},
            ]}}}},
    ]
    edges = [{"source": "regional", "target": "plan", "relation": "regional_plan"}]
    for index, (kind, host, result_id, result_observation) in enumerate(readers):
        execution = f"exec{index}"
        read = f"read{index}"
        attributes = {"region": "eu", "global_pid": "1"}
        attributes["worker_host" if kind == "worker_execution" else "coordinator_host"] = host
        if result_observation is not None:
            attributes["result_observation"] = result_observation
        nodes.append({"id": execution, "kind": kind, "attributes": attributes})
        nodes.append({"id": read, "kind": "worker_operator" if kind == "worker_execution"
                      else "regional_operator", "attributes": {"properties": {
                          "Node Type": "Function Scan",
                          "Function Call": f"read_intermediate_result('{result_id}'::text, 'binary')"}}})
        edges.append({"source": execution, "target": read, "relation":
                      "actual_worker_plan" if kind == "worker_execution" else "coordinator_task_plan"})
    return {"nodes": nodes, "edges": edges}


class BroadcastEvidenceTest(unittest.TestCase):
    def test_keeps_measured_destination_and_unresolved_reader_separate(self):
        graph = {"nodes": [
            {"id": "regional", "kind": "regional_execution", "attributes": {"region": "eu", "global_pid": "1"}},
            {"id": "plan", "kind": "regional_operator", "attributes": {"properties": {
                "Node Type": "Custom Scan", "Distributed Query": {"Subplans": [
                    {"Intermediate Data Size": "110 bytes", "Result destination": "Send to 2 nodes"},
                    {"Intermediate Data Size": "14 bytes", "Result destination": "Write locally"},
                ]}}}},
            {"id": "worker", "kind": "worker_execution", "attributes": {"region": "eu", "global_pid": "1", "worker_host": "w1"}},
            {"id": "read", "kind": "worker_operator", "attributes": {"properties": {
                "Node Type": "Function Scan", "Function Call": "read_intermediate_result('1_1'::text, 'binary')"}}},
        ], "edges": [
            {"source": "regional", "target": "plan", "relation": "regional_plan"},
            {"source": "worker", "target": "read", "relation": "actual_worker_plan"},
        ]}
        nodes, candidates = broadcast_evidence(graph)
        self.assertEqual(len(nodes), 2)
        source = nodes[0]["attributes"]
        self.assertEqual(source["materialized_bytes_per_destination"]["value"], 110)
        self.assertEqual(source["reported_remote_node_count"], 2)
        self.assertIsNone(source["network_bytes"]["value"])
        self.assertEqual(source["result_id_availability"], "unavailable")
        self.assertEqual(len(candidates), 1)
        graph["nodes"][2]["attributes"]["global_pid"] = "2"
        nodes, candidates = broadcast_evidence(graph)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(candidates, [])


class BroadcastFileBytesTest(unittest.TestCase):
    def test_new_capture_sums_exact_file_bytes_once_per_worker_copy(self):
        graph = graph_with_readers([
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 2621}])),
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 2621}])),
            ("worker_execution", "w2", "1_1", observation([
                {"result_id": "1_1", "file_bytes": 2621}, {"result_id": "1_3", "file_bytes": 0}])),
            ("coordinator_task_execution", "c1", "1_2", observation(
                [{"result_id": "1_2", "file_bytes": None}],
                reason="distributed_transaction_identity_unobserved", transaction=False)),
        ])
        nodes, _ = broadcast_evidence(graph)
        readers = [node["attributes"] for node in nodes if node["kind"] == "broadcast_reader"]
        self.assertEqual(len(readers), 4)
        worker = next(item for item in readers if item["host"] == "w1")
        measurement = worker["materialized_file_bytes"]
        self.assertEqual(measurement["value"], 2621)
        self.assertEqual(measurement["availability"], "observed")
        self.assertEqual(measurement["source"], "target_intermediate_file_stat")
        self.assertEqual(measurement["metric_definition_id"], "citus.broadcast_reader_file_bytes.v1")
        self.assertEqual(measurement["semantics"], "citus_broadcast_result_file_bytes_at_reader")
        self.assertEqual(worker["reader_site"], "worker")
        coordinator = next(item for item in readers if item["host"] == "c1")
        self.assertEqual(coordinator["reader_site"], "regional_coordinator")
        self.assertIsNone(coordinator["materialized_file_bytes"]["value"])
        self.assertEqual(coordinator["materialized_file_bytes"]["reason_code"],
                         "distributed_transaction_identity_unobserved")

        summary = broadcast_copy_summary(nodes)
        self.assertEqual(summary["broadcast_expected_worker_copy_count"], 2)
        self.assertEqual(summary["broadcast_worker_copy_count"], 2)
        self.assertEqual(summary["broadcast_coordinator_local_copy_count"], 1)
        self.assertEqual(summary["broadcast_worker_copy_bytes"], 2 * 2621)
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "observed")
        self.assertIsNone(summary["broadcast_worker_copy_bytes_observed_lower_bound"])
        definition = summary["broadcast_worker_copy_bytes_definition"]
        self.assertEqual(definition["metric_definition_id"], "citus.broadcast_worker_copy_file_bytes.v1")
        self.assertIn("citus_fetch_batch_materialized_bytes", definition["not_comparable_with"])

    def test_empty_result_file_is_observed_zero_not_missing(self):
        measurement = reader_file_measurement(
            observation([{"result_id": "9_1", "file_bytes": 0}]), "9_1")
        self.assertEqual(measurement["value"], 0)
        self.assertEqual(measurement["availability"], "observed")

    def test_old_capture_without_event_is_missing_never_zero(self):
        graph = graph_with_readers([
            ("worker_execution", "w1", "1_1", None),
            ("worker_execution", "w2", "1_1", None),
        ])
        nodes, _ = broadcast_evidence(graph)
        for node in nodes:
            if node["kind"] != "broadcast_reader":
                continue
            measurement = node["attributes"]["materialized_file_bytes"]
            self.assertIsNone(measurement["value"])
            self.assertEqual(measurement["availability"], "missing")
            self.assertEqual(measurement["reason_code"], "broadcast_read_observation_not_captured")
        summary = broadcast_copy_summary(nodes)
        self.assertIsNone(summary["broadcast_worker_copy_bytes"])
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "missing")
        self.assertEqual(summary["broadcast_worker_copy_bytes_observed_count"], 0)
        # The coordinator's EXPLAIN size is never substituted for the file size.
        source = next(node for node in nodes if node["kind"] == "broadcast_result")
        self.assertEqual(source["attributes"]["materialized_bytes_per_destination"]["value"], 110)

    def test_partial_copies_and_incomplete_coverage_are_lower_bounds(self):
        graph = graph_with_readers([
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 500}])),
            ("worker_execution", "w2", "1_1", observation(
                [{"result_id": "1_1", "file_bytes": None}], reason="result_file_missing")),
        ])
        nodes, _ = broadcast_evidence(graph)
        summary = broadcast_copy_summary(nodes)
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "partial")
        self.assertIsNone(summary["broadcast_worker_copy_bytes"])
        self.assertEqual(summary["broadcast_worker_copy_bytes_observed_lower_bound"], 500)

        graph = graph_with_readers([
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 500}])),
        ], send_to=2)
        nodes, _ = broadcast_evidence(graph)
        summary = broadcast_copy_summary(nodes)
        self.assertEqual(summary["broadcast_expected_worker_copy_count"], 2)
        self.assertEqual(summary["broadcast_worker_copy_count"], 1)
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "partial")
        self.assertEqual(summary["broadcast_worker_copy_bytes_observed_lower_bound"], 500)

    def test_disagreeing_reader_sizes_for_one_copy_are_not_summed(self):
        graph = graph_with_readers([
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 500}])),
            ("worker_execution", "w1", "1_1", observation([{"result_id": "1_1", "file_bytes": 600}])),
            ("worker_execution", "w2", "1_1", observation([{"result_id": "1_1", "file_bytes": 500}])),
        ])
        nodes, _ = broadcast_evidence(graph)
        summary = broadcast_copy_summary(nodes)
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "partial")
        self.assertEqual(summary["broadcast_worker_copy_bytes_observed_lower_bound"], 500)

    def test_foreign_or_mismatched_observations_are_rejected(self):
        fetch = {"kind": "citus_intermediate_fetch", "measurement_kind": "observed",
                 "byte_semantics": "citus_fetch_batch_materialized_bytes", "batch_bytes": 4096,
                 "output_row_count": 1}
        self.assertEqual(reader_file_measurement(fetch, "1_1")["reason_code"],
                         "broadcast_read_observation_not_captured")
        other = observation([{"result_id": "2_1", "file_bytes": 77}])
        measurement = reader_file_measurement(other, "1_1")
        self.assertIsNone(measurement["value"])
        self.assertEqual(measurement["reason_code"], "result_id_not_in_broadcast_read_observation")
        bad = observation([{"result_id": "1_1", "file_bytes": True}])
        self.assertIsNone(reader_file_measurement(bad, "1_1")["value"])
        self.assertEqual(broadcast_copy_summary([])["broadcast_worker_copy_bytes_availability"],
                         "not_applicable")


class BroadcastReadSchemaTest(unittest.TestCase):
    def setUp(self):
        schema = json.loads((ROOT / "schemas/postgres-plan-event.schema.json").read_text())
        self.schema = schema["properties"]["result_observation"]

    def test_schema_accepts_extension_shape(self):
        jsonschema.validate(observation([{"result_id": "1_1", "file_bytes": 2621}]), self.schema)
        jsonschema.validate(observation([{"result_id": "1_1", "file_bytes": None}],
                                        reason="distributed_transaction_identity_unobserved",
                                        transaction=False), self.schema)
        jsonschema.validate(None, self.schema)

    def test_schema_rejects_invalid_broadcast_observations(self):
        for mutate in (
            lambda item: item["results"][0].update(file_bytes=-1),
            lambda item: item["results"][0].update(result_id="../x"),
            lambda item: item.update(reason_code="estimated"),
            lambda item: item.update(byte_semantics="citus_fetch_batch_materialized_bytes"),
            lambda item: item.pop("results"),
            lambda item: item.update(extra=1),
        ):
            item = observation([{"result_id": "1_1", "file_bytes": 2621}])
            mutate(item)
            with self.subTest(item=item), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(item, self.schema)

    def test_extension_emits_every_schema_field_and_reason(self):
        event = (ROOT / "extensions/citracer_pg/src/event.c").read_text()
        body = event.split("append_broadcast_read_observation(StringInfo output,", 1)[1].split(
            "\nstatic void\nappend_result_observation", 1)[0]
        branch = self.schema["oneOf"][-1]
        for field in branch["required"]:
            self.assertRegex(body, rf'"{field}"|\\"{field}\\"')
        for reason in branch["properties"]["reason_code"]["enum"]:
            if reason is not None:
                self.assertIn(f'"{reason}"', body)
        self.assertEqual(
            sorted(re.findall(r'reason = "([a-z_]+)"', body)),
            sorted(reason for reason in branch["properties"]["reason_code"]["enum"] if reason),
        )


class BroadcastProjectionTest(unittest.TestCase):
    def test_worker_execution_keeps_only_broadcast_read_observation(self):
        source = (ROOT / "src/citracer/reconstruction/logical.py").read_text()
        self.assertIn('broadcast_read.get("kind") == CITUS_BROADCAST_READ_OBSERVATION_KIND', source)


def _bundle_path():
    value = os.environ.get("CITRACER_BROADCAST_BUNDLE")
    return Path(value) if value else None


@unittest.skipUnless(
    _bundle_path() and _bundle_path().exists(),
    "Archived real broadcast capture: set CITRACER_BROADCAST_BUNDLE to a "
    "collector-bundle.json[.gz] with a 'Send to N nodes' subplan",
)
class RealBroadcastCaptureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from citracer.trace.document import build_trace_document

        path = _bundle_path()
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as handle:
            cls.bundle = json.load(handle)
        cls.build = staticmethod(build_trace_document)

    def summary(self, bundle):
        document = self.build(bundle, source_bundle_ref="archived-broadcast-capture")
        graph = document["intermediate_result_graph"]
        return graph["summary"], [n for n in graph["nodes"] if n["kind"] == "broadcast_reader"]

    def test_archived_capture_reports_missing_not_zero(self):
        summary, readers = self.summary(self.bundle)
        self.assertGreater(summary["broadcast_result_count"], 0)
        self.assertGreater(summary["broadcast_worker_copy_count"], 0)
        self.assertIsNone(summary["broadcast_worker_copy_bytes"])
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "missing")
        for reader in readers:
            self.assertIsNone(reader["attributes"]["materialized_file_bytes"]["value"])

    def test_same_capture_with_reader_event_sums_each_worker_copy_once(self):
        bundle = copy.deepcopy(self.bundle)
        size = 2621
        call = re.compile(r"read_intermediate_result\('([^']+)'")
        for document in bundle.get("worker_actual_plans", []):
            ids = sorted(set(call.findall(json.dumps(document.get("plan")))))
            if ids:
                document["result_observation"] = observation(
                    [{"result_id": result_id, "file_bytes": size} for result_id in ids])
        summary, readers = self.summary(bundle)
        copies = summary["broadcast_worker_copy_count"]
        self.assertEqual(summary["broadcast_worker_copy_bytes_availability"], "observed")
        self.assertEqual(summary["broadcast_worker_copy_bytes"], copies * size)
        self.assertLess(copies, sum(1 for r in readers if r["attributes"]["reader_site"] == "worker"))


if __name__ == "__main__":
    unittest.main()
