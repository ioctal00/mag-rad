import unittest

from citracer.agent.assemble import coordinator_task_documents
from citracer.core.artifacts import prepare_bundle_with_artifacts, ARTIFACT_ID_KEY
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle
from citracer.analysis.accounting import build_execution_account


class CoordinatorTaskTest(unittest.TestCase):
    def test_local_task_has_its_own_plan_and_coordinator_placement(self):
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        bundle["coordinator_task_plans"] = [{
            "region": regional["region"], "global_pid": regional["global_pid"],
            "coordinator_pid": "999", "coordinator_host": "coord",
            "backend_lineage_id": "coord:999:start", "backend_statement_sequence": 3,
            "plan": {"Plan": {"Node Type": "Hash Join", "Actual Rows": 10,
                               "Temp Written Blocks": 99999,
                               "Actual Loops": 1, "Plans": []}},
        }]
        document = build_trace_document(bundle)
        self.assertTrue(document["validation"]["valid"])
        graph = document["operator_execution_graph"]
        tasks = [n for n in graph["nodes"] if n["kind"] == "coordinator_task_execution"]
        self.assertEqual(len(tasks), 1)
        task_id = tasks[0]["id"]
        ownership = [e for e in graph["edges"] if e["relation"] == "coordinator_task_plan"]
        self.assertEqual(ownership[0]["source"], task_id)
        self.assertTrue(any(e["relation"] == "coordinator_task_execution" and e["target"] == task_id
                            for e in graph["edges"]))
        placement = document["runtime_placement_graph"]
        machines = {n["id"]: n for n in placement["nodes"]}
        bindings = {b["logical_node_id"]: b["physical_node_id"] for b in placement["bindings"]}
        self.assertEqual(bindings[task_id], bindings[ownership[0]["target"]])
        self.assertEqual(machines[bindings[task_id]]["attributes"]["role"], "regional_coordinator")
        ledger = build_execution_account(document)["ledgers"]["coordinators"]
        task_account = ledger["coordinator_tasks"][task_id]
        self.assertEqual(task_account["ownership_status"], "unique")
        self.assertEqual(task_account["plan"]["root_temp_written_blocks"]["value"], 99999)
        baseline = build_execution_account(build_trace_document(trace_bundle()))["ledgers"]["coordinators"]
        self.assertEqual(ledger["regional"], baseline["regional"])
        spill = next(d for d in document["regime_characterization"]["domains"] if d["domain_id"] == "disk_spill")
        signal = next(s for s in spill["signals"] if s["name"] == "statement_temp_written_blocks_max")
        self.assertEqual(signal["value"], 99999)

        bundle["coordinator_task_plans"][0]["global_pid"] = "999999"
        unmatched = build_trace_document(bundle)["operator_execution_graph"]
        self.assertTrue(any(e["relation"] == "unclassified_coordinator_task_evidence"
                            for e in unmatched["edges"]))
        self.assertFalse(any(e["relation"] == "coordinator_task_execution"
                             for e in unmatched["edges"]))

    def setUp(self):
        self.node = {"node_id": "coord", "node_role": "coordinator", "logical_region": "eu"}
        self.root = {"pid": 10, "global_pid": 10010}
        self.task = {"pid": 11, "global_pid": 10010, "citus_backend_global_pid": 10010,
                     "global_pid_consistent": True, "capture_role": "task_plan"}

    def test_only_separate_coordinator_task_backends_with_matching_direct_identity(self):
        task = self.task
        documents = [(self.node, d) for d in [
            task, {**task, "pid": 10}, {**task, "capture_role": "citus_control"},
            {**task, "citus_backend_global_pid": None},
            {**task, "citus_backend_global_pid": 999},
        ]]
        documents.append(({**self.node, "node_role": "worker"}, task))
        self.assertEqual(coordinator_task_documents(
            documents, [(self.node, self.root)], {("eu", 10010)}), [(self.node, task)])
        self.assertEqual(coordinator_task_documents(
            [(self.node, task)], [(self.node, self.root)], {("us", 10010)}), [])

    def test_conflicting_identity_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "conflicting Citus global PID"):
            coordinator_task_documents(
                [(self.node, {**self.task, "global_pid_consistent": False})],
                [(self.node, self.root)], {("eu", 10010)})

    def test_coordinator_task_plan_has_separate_artifact_identity(self):
        bundle, inventory = prepare_bundle_with_artifacts({
            "trace_token": "test", "coordinator_task_plans": [{
                "coordinator_pid": "11", "region": "eu", "global_pid": "10010",
                "plan": {"Plan": {"Node Type": "Hash Join"}},
            }],
        })
        self.assertIn(ARTIFACT_ID_KEY, bundle["coordinator_task_plans"][0])
        self.assertEqual(inventory["artifacts"][0]["kind"], "coordinator_task_plan")
