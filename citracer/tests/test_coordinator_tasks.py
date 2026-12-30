import unittest
from copy import deepcopy

from citracer.agent.assemble import coordinator_task_documents, regional_stage_plans
from citracer.reconstruction.plans import correlation_sql_hash
from citracer.core.artifacts import prepare_bundle_with_artifacts, ARTIFACT_ID_KEY
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle
from citracer.analysis.accounting import build_execution_account


class CoordinatorTaskTest(unittest.TestCase):
    def test_one_connection_two_local_queries_requires_a_unique_task_fingerprint(self):
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        task = regional["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"][0]
        task["Node"] = "host=localhost port=5432 dbname=app"
        bundle["worker_actual_plans"] = bundle["worker_actual_plans"][1:]
        second = deepcopy(regional)
        second["source_remote_sql"] += " LIMIT 10"
        second["started_at_unix"] += 1
        second["finished_at_unix"] += 1
        second_task = second["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"][0]
        second_task["Query"] += " LIMIT 10"
        bundle["regional_plans"].append(second)
        scans = bundle["gac_plan"]["Plan"]["Plans"]
        scans.append({**deepcopy(scans[0]), "Remote SQL": second["source_remote_sql"]})
        bundle["coordinator_task_plans"] = [{
            "region": regional["region"], "global_pid": regional["global_pid"],
            "coordinator_pid": "9909", "correlation_text_sha256": correlation_sql_hash(task["Query"]),
            "plan": {"Plan": {"Node Type": "Sort", "Actual Rows": 2, "Temp Written Blocks": 9}},
        }]
        graph = build_trace_document(bundle)["operator_execution_graph"]
        owner, = [e["source"] for e in graph["edges"] if e["relation"] == "coordinator_task_execution"]
        root = next(n for n in graph["nodes"] if n["id"] == owner)
        self.assertEqual(root["attributes"]["source_remote_sql"], regional["source_remote_sql"])
        job = second["plan"]["Plan"]["Distributed Query"]["Job"]
        job["Task Count"] += 1
        incomplete = build_trace_document(bundle)["operator_execution_graph"]
        self.assertTrue(any(e["relation"] == "unclassified_coordinator_task_evidence"
                            for e in incomplete["edges"]))
        job["Task Count"] -= 1
        second_task["Query"] = task["Query"]
        ambiguous = build_trace_document(bundle)["operator_execution_graph"]
        self.assertTrue(any(e["relation"] == "unclassified_coordinator_task_evidence"
                            for e in ambiguous["edges"]))

    def test_only_declared_preparation_is_additive_when_query_text_is_suppressed(self):
        plan = {"Node Type": "Aggregate", "Plans": [{"Node Type": "Seq Scan"}]}
        subplan = {"PlannedStmt": [{"Plan": plan}]}
        outer = {"Plan": {"Node Type": "Sort", "Plans": [
            {"Node Type": "Custom Scan", "Distributed Query": {"Subplans": [subplan]}}
        ]}}
        task = {"capture_role": "task_plan", "nesting_level": 1, "plan": {"Plan": plan}}
        preparation = {**task, "query_id": 7, "source_text_sha256": correlation_sql_hash("")}
        events = [
            {**task, "source_text_sha256": correlation_sql_hash("SELECT count(*) FROM t")},
            task,  # Neither raw text nor an empty SQL fingerprint.
            {**preparation, "plan": {"Plan": {"Node Type": "Aggregate"}}},
            {**preparation, "nesting_level": 2},
            preparation,
            preparation,  # One declaration, two observations.
        ]
        stages = regional_stage_plans(events, self.node, {}, outer_plan=outer)
        self.assertEqual([s["query_id"] for s in stages], ["7"])
        self.assertEqual(regional_stage_plans(events, self.node, {}, outer_plan=plan), [])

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
        # The outer-plan view is unchanged; only the all-roots total gains the task.
        totals = "coordinator_plan_root_resources"
        without_totals = lambda regional: {
            key: {name: value for name, value in entry.items() if name != totals}
            for key, entry in regional.items()
        }
        self.assertEqual(without_totals(ledger["regional"]), without_totals(baseline["regional"]))
        (entry,) = ledger["regional"].values()
        (base_entry,) = baseline["regional"].values()
        # The fixture's outer root reports no temp counter: missing is not zero,
        # so the total keeps the task value and is marked partial.
        self.assertIsNone(base_entry[totals]["temp_written_blocks"]["value"])
        self.assertEqual(entry[totals]["temp_written_blocks"]["value"], 99999)
        self.assertEqual(entry[totals]["temp_written_blocks"]["coverage_status"], "partial")
        self.assertEqual(entry[totals]["components"]["local_tasks"]["temp_written_blocks"]["value"], 99999)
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
