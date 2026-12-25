"""Identity of Citus repartition join tasks hidden by EXPLAIN.

Citus 14 omits the task list of a repartition job. Each join task reads one
partition id from every dependent job (repartition_<job>_<map>_<partition>),
so an executed plan identifies its task without a Citus task id. These tests
cover that resolution and the cases where it must stay partial.
"""
from __future__ import annotations

import unittest
from copy import deepcopy

from citracer.analysis.repartition import replay_repartition_tasks
from citracer.reconstruction.repartition_tasks import (
    merge_task_identity,
    resolve_merge_tasks,
    unlisted_repartition_jobs,
)
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle

HIDDEN = "None, not supported for re-partition queries"


def read_call(job: int, partition: int, maps: int = 2) -> str:
    ids = ",".join(f"repartition_{job}_{m}_{partition}" for m in range(1, maps + 1))
    return f"read_intermediate_results('{{{ids}}}'::text[], 'binary'::citus_copy_format)"


def join_plan(partition: int, jobs=(41, 42), maps: int = 2) -> dict:
    scans = [
        {"Node Type": "Function Scan", "Function Name": "read_intermediate_results",
         "Function Call": read_call(job, partition, maps), "Actual Rows": 3}
        for job in jobs
    ]
    return {"Plan": {"Node Type": "Aggregate", "Actual Rows": 1, "Plans": [
        {"Node Type": "Hash Join", "Actual Rows": 3, "Plans": scans}]}}


def stage(task_count: int = 2, maps=(2, 2)) -> dict:
    return {"Node Type": "Custom Scan", "Custom Plan Provider": "Citus Adaptive",
            "Distributed Query": {"Job": {
                "Task Count": task_count,
                "Tasks Shown": HIDDEN,
                "Dependent Jobs": [
                    {"Map Task Count": count, "Merge Task Count": task_count}
                    for count in maps
                ],
            }}}


def map_plan(shard_ordinal: int) -> dict:
    return {
        "Plan": {
            "Node Type": "Seq Scan",
            "Relation Name": f"events_{100 + shard_ordinal}",
            "Actual Rows": 10,
            "Temp Written Blocks": 0,
        }
    }


def bundle_with_join_tasks(
    worker_partitions,
    coordinator_partitions=(),
    *,
    jobs=(41, 42),
    map_plan_count: int = 4,
):
    bundle = trace_bundle()
    regional = bundle["regional_plans"][0]
    hidden = stage()
    regional["plan"]["Plan"]["Distributed Query"]["Subplans"] = [{"PlannedStmt": [hidden]}]
    regional["citus_internal_stage_plans"] = [{"plan": {"Plan": hidden}}]
    template = bundle["worker_actual_plans"][0]
    for ordinal in range(map_plan_count):
        worker = deepcopy(template)
        worker.update(
            worker_pid=str(7100 + ordinal), query_id="-716", capture_role="task_plan",
            worker_endpoint="10.0.0.8", worker_host="eu-worker-8", query_text="",
            correlation_text_sha256=f"1{ordinal:063x}",
            plan=map_plan(ordinal),
        )
        bundle["worker_actual_plans"].append(worker)
    for ordinal, partition in enumerate(worker_partitions):
        worker = deepcopy(template)
        worker.update(
            worker_pid=str(7200 + ordinal), query_id="-717", capture_role="task_plan",
            worker_endpoint="10.0.0.9", worker_host="eu-worker-9", query_text="",
            correlation_text_sha256=f"{ordinal:064x}",
            plan=join_plan(partition, jobs),
        )
        bundle["worker_actual_plans"].append(worker)
    bundle["coordinator_task_plans"] = [
        {"region": "eu", "global_pid": "1001", "coordinator_pid": "5002",
         "backend_statement_sequence": ordinal + 1, "capture_role": "task_plan",
         "plan": join_plan(partition, jobs)}
        for ordinal, partition in enumerate(coordinator_partitions)
    ]
    return bundle


class MergeTaskIdentityTest(unittest.TestCase):
    def test_unrelated_function_cannot_supply_an_intermediate_read(self):
        self.assertIsNone(merge_task_identity({"Function Name": "other",
                                               "Function Call": read_call(41, 1)}))
        self.assertIsNone(merge_task_identity({"Function Call": "not_" + read_call(41, 1)}))
        self.assertIsNotNone(merge_task_identity({"Function Call": "pg_catalog." + read_call(41, 1)}))

    def test_identity_is_dependent_jobs_and_single_partition(self):
        identity = merge_task_identity(join_plan(5, jobs=(42, 41), maps=8))
        self.assertEqual(identity["dependent_job_ids"], ["41", "42"])
        self.assertEqual(identity["destination_partition_id"], 5)
        self.assertEqual(identity["map_task_counts"], [8, 8])

    def test_plan_reading_two_partitions_or_none_has_no_identity(self):
        mixed = join_plan(1)
        mixed["Plan"]["Plans"][0]["Plans"][1]["Function Call"] = read_call(42, 2)
        self.assertIsNone(merge_task_identity(mixed))
        self.assertIsNone(merge_task_identity({"Plan": {"Node Type": "Seq Scan"}}))
        self.assertIsNone(merge_task_identity({"Plan": {
            "Node Type": "Function Scan",
            "Function Call": "read_intermediate_result('1_1'::text, 'binary')"}}))

    def test_partially_listed_or_unparsable_jobs_are_not_resolution_targets(self):
        self.assertEqual(unlisted_repartition_jobs(stage(12, (8, 8))),
                         [{"task_count": 12, "map_task_counts": [8, 8]}])
        listed = stage()
        listed["Distributed Query"]["Job"]["Tasks"] = [{"Task ID": "1"}]
        self.assertEqual(unlisted_repartition_jobs(listed), [])
        shown = stage()
        shown["Distributed Query"]["Job"]["Tasks Shown"] = "All"
        self.assertEqual(unlisted_repartition_jobs(shown), [])

    def test_range_partitions_need_not_start_at_zero(self):
        jobs = [{"task_count": 2, "map_task_counts": [2, 2]}]
        candidates = [(f"e{p}", merge_task_identity(join_plan(p))) for p in (1, 2)]
        resolved, issues = resolve_merge_tasks(jobs, candidates)
        self.assertEqual(sorted(resolved), ["e1", "e2"])
        self.assertEqual(issues, [])

    def test_repeated_partition_and_excess_partitions_stay_unresolved(self):
        jobs = [{"task_count": 2, "map_task_counts": [2, 2]}]
        repeated = [("a", merge_task_identity(join_plan(0))),
                    ("b", merge_task_identity(join_plan(0))),
                    ("c", merge_task_identity(join_plan(1)))]
        resolved, issues = resolve_merge_tasks(jobs, repeated)
        self.assertEqual(sorted(resolved), ["c"])
        self.assertEqual(issues[0]["code"], "repartition_task_partition_observed_more_than_once")
        excess = [(f"e{p}", merge_task_identity(join_plan(p))) for p in (0, 1, 2)]
        resolved, issues = resolve_merge_tasks(jobs, excess)
        self.assertEqual(resolved, {})
        self.assertEqual(issues[0]["code"], "repartition_task_partitions_exceed_task_count")

    def test_owner_must_be_unique_and_shape_must_agree(self):
        two_jobs = [{"task_count": 2, "map_task_counts": [2, 2]},
                    {"task_count": 2, "map_task_counts": [2, 2]}]
        candidates = [("a", merge_task_identity(join_plan(0, (41, 42)))),
                      ("b", merge_task_identity(join_plan(0, (51, 52))))]
        resolved, issues = resolve_merge_tasks(two_jobs, candidates)
        self.assertEqual(resolved, {})
        self.assertEqual({i["code"] for i in issues},
                         {"repartition_task_partition_owner_not_unique"})
        wrong_maps = [{"task_count": 2, "map_task_counts": [3, 3]}]
        self.assertEqual(resolve_merge_tasks(wrong_maps, candidates[:1])[0], {})
        one_job = [{"task_count": 2, "map_task_counts": [2]}]
        self.assertEqual(resolve_merge_tasks(one_job, candidates[:1])[0], {})


class CompactTraceReplayTest(unittest.TestCase):
    def stored(self, workers=(0,), local=(1,)):
        graph = build_trace_document(bundle_with_join_tasks(workers, local))["operator_execution_graph"]
        for node in graph["nodes"]:
            node["attributes"].pop("citus_repartition_merge_identity", None)
            node["attributes"].pop("resolved_repartition_tasks", None)
        return graph

    def test_reads_old_operator_plans_without_overwriting_validation(self):
        graph = self.stored()
        original = deepcopy(graph)
        regional, = replay_repartition_tasks(graph).values()
        self.assertEqual(set(regional["resolved"].values()), {"41+42:0", "41+42:1"})
        self.assertEqual(len(regional["map_candidates"]), 4)
        self.assertEqual(regional["expected_maps"], 4)
        self.assertEqual(regional["issues"], [])
        self.assertEqual(graph, original)

    def test_missing_or_duplicate_partitions_cannot_be_filled_from_task_count(self):
        missing, = replay_repartition_tasks(self.stored(local=())).values()
        self.assertEqual(missing["expected"], 2)
        self.assertEqual(len(missing["resolved"]), 1)
        repeated, = replay_repartition_tasks(self.stored(local=(0,))).values()
        self.assertFalse(repeated["resolved"])
        self.assertTrue(repeated["issues"])

    def test_wrong_backend_or_unowned_stage_invalidates_replay(self):
        graph = self.stored()
        next(n for n in graph["nodes"] if n["kind"] == "coordinator_task_execution"
             )["attributes"]["global_pid"] = "wrong"
        with self.assertRaisesRegex(ValueError, "session"):
            replay_repartition_tasks(graph)
        graph = self.stored()
        graph["edges"] = [e for e in graph["edges"] if e["relation"] != "citus_internal_stage_plan"]
        with self.assertRaisesRegex(ValueError, "stage"):
            replay_repartition_tasks(graph)


class RepartitionTaskCoverageTest(unittest.TestCase):
    def coverage(self, document):
        return document["operator_execution_graph"]["coverage"]

    def test_all_hidden_tasks_resolved_across_worker_and_coordinator(self):
        document = build_trace_document(bundle_with_join_tasks([0], [1]))
        coverage = self.coverage(document)
        tasks, workers = coverage["citus_tasks"], coverage["actual_worker_plans"]
        self.assertEqual(tasks["status"], "complete")
        self.assertEqual(tasks["resolved_repartition_tasks"], 2)
        self.assertNotIn("reason_code", tasks)
        self.assertEqual(workers["status"], "complete")
        self.assertEqual(workers["attribution_status"], "repartition_partition_identity")
        self.assertEqual(workers["matched_tasks"], 3)  # two listed tasks + partition 0
        self.assertEqual(workers["coordinator_local_tasks"], 1)
        self.assertEqual(workers["repartition_stage_worker_plans"], 5)  # 4 map + 1 join
        self.assertEqual(workers["resolved_repartition_worker_tasks"], 1)
        self.assertEqual(workers["observed"], 7)  # 2 listed + 4 map + 1 join (not counted twice)
        self.assertEqual(document["evidence_coverage"]["identity"]["status"], "complete")
        self.assertNotIn("actual_worker_plans",
                         document["validation"].get("incomplete_layers") or [])
        spill_coverage = next(
            d["coverage"]
            for d in document["regime_characterization"]["domains"]
            if d["domain_id"] == "disk_spill"
        )
        self.assertEqual(spill_coverage["worker_plans"]["expected"], 7)
        self.assertEqual(spill_coverage["worker_plans"]["observed"], 7)
        self.assertEqual(spill_coverage["worker_plans"]["status"], "complete")
        # 10 GAC/regional/worker/local-task roots + 1 Citus internal stage root.
        self.assertEqual(spill_coverage["statement_buffers"]["expected"], 11)
        self.assertEqual(spill_coverage["statement_buffers"]["observed"], 11)
        self.assertEqual(spill_coverage["statement_buffers"]["status"], "complete")
        statuses = [
            node["attributes"]["citus_repartition_merge_identity"]["task_identity_status"]
            for node in document["operator_execution_graph"]["nodes"]
            if "citus_repartition_merge_identity" in node["attributes"]
        ]
        self.assertEqual(statuses, ["resolved", "resolved"])

    def test_missing_map_worker_plan_marks_repartition_partial(self):
        document = build_trace_document(bundle_with_join_tasks([0], [1], map_plan_count=3))
        graph = document["operator_execution_graph"]
        workers = graph["coverage"]["actual_worker_plans"]
        self.assertEqual(workers["status"], "partial")
        self.assertEqual(workers["missing_repartition_map_tasks"], 1)
        self.assertIn("missing_repartition_map_worker_plans",
                      {issue["code"] for issue in graph["issues"]})
        self.assertEqual(document["evidence_coverage"]["identity"]["status"], "partial")
        self.assertIn("actual_worker_plans", document["validation"]["incomplete_layers"])
        spill_coverage = next(
            d["coverage"]
            for d in document["regime_characterization"]["domains"]
            if d["domain_id"] == "disk_spill"
        )
        self.assertEqual(spill_coverage["worker_plans"]["expected"], 7)
        self.assertEqual(spill_coverage["worker_plans"]["observed"], 6)
        self.assertEqual(spill_coverage["worker_plans"]["status"], "partial")

    def test_per_socket_fdw_overage_marks_branch_partial_even_if_global_sum_balances(self):
        bundle = trace_bundle()
        bundle["gac_network_observation"] = {
            "availability": "observed",
            "byte_semantics": "linux_tcp_info_bytes_received",
            "total_bytes_received": 1000,
            "endpoints": [
                {
                    "socket_cookie": 101,
                    "local_address": "10.0.0.1",
                    "local_port": 40001,
                    "remote_address": "10.0.1.1",
                    "remote_port": 5432,
                    "bytes_received": 500,
                },
                {
                    "socket_cookie": 202,
                    "local_address": "10.0.0.1",
                    "local_port": 40002,
                    "remote_address": "10.0.2.1",
                    "remote_port": 5432,
                    "bytes_received": 500,
                },
            ],
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "availability": "observed",
                    "socket_cookie": 101,
                    "bytes_received": 350,
                    "coverage": {"status": "complete"},
                },
                {
                    "branch_id": "fdw-branch-2",
                    "availability": "observed",
                    "socket_cookie": 101,
                    "bytes_received": 250,
                    "coverage": {"status": "complete"},
                },
                {
                    "branch_id": "fdw-branch-3",
                    "availability": "observed",
                    "socket_cookie": 202,
                    "bytes_received": 400,
                    "coverage": {"status": "complete"},
                },
            ],
            "reconciliation": {
                "branch_bytes_received": 1000,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }
        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        trace_node = next(n for n in graph["nodes"] if n["kind"] == "trace")
        reconcil = trace_node["attributes"]["fdw_network_reconciliation"]
        self.assertEqual(reconcil["socket_overage_count"], 1)
        self.assertEqual(reconcil["socket_overage_bytes_received"], 100)
        self.assertIn("fdw_socket_branch_overage", {i["code"] for i in graph["issues"]})
        obs_by_branch = {
            n["attributes"]["fdw_branch_id"]: n["attributes"]
            for n in graph["nodes"]
            if n["kind"] == "fdw_network_observation"
        }
        self.assertEqual(obs_by_branch["fdw-branch-1"]["coverage"]["status"], "partial")
        self.assertEqual(obs_by_branch["fdw-branch-2"]["coverage"]["status"], "partial")
        self.assertEqual(obs_by_branch["fdw-branch-3"]["coverage"]["status"], "complete")

    def test_missing_partition_stays_partial_and_is_not_filled_in(self):
        document = build_trace_document(bundle_with_join_tasks([0]))
        workers = self.coverage(document)["actual_worker_plans"]
        self.assertEqual(workers["status"], "partial")
        self.assertEqual(workers["resolved_repartition_tasks"], 1)
        self.assertEqual(workers["unresolved_repartition_tasks"], 1)
        self.assertEqual(workers["reason_code"], "citus_repartition_task_list_not_exposed")
        self.assertEqual(workers["missing_tasks"], 1)
        self.assertEqual(document["evidence_coverage"]["identity"]["status"], "partial")

    def test_repeated_partition_is_reported_and_unresolved(self):
        document = build_trace_document(bundle_with_join_tasks([0, 0, 1]))
        graph = document["operator_execution_graph"]
        workers = graph["coverage"]["actual_worker_plans"]
        self.assertEqual(workers["status"], "partial")
        self.assertEqual(workers["resolved_repartition_tasks"], 1)
        self.assertIn("repartition_task_partition_observed_more_than_once",
                      {issue["code"] for issue in graph["issues"]})

    def test_reads_of_unexpected_job_shape_are_not_resolved(self):
        document = build_trace_document(bundle_with_join_tasks([0, 1], jobs=(41,)))
        workers = self.coverage(document)["actual_worker_plans"]
        self.assertEqual(workers["status"], "partial")
        self.assertNotIn("resolved_repartition_tasks", workers)
        self.assertEqual(workers["unresolved_repartition_tasks"], 2)


if __name__ == "__main__":
    unittest.main()
