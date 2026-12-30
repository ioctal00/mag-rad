"""Branch-level alignment between two execution accounts.

The exact key of an FDW branch includes its position in the GAC plan. A change
that adds or removes one GAC operator above an otherwise unchanged branch must
not hide the per-branch comparison: the branch level matches by region and
remote SQL. Citus task boundaries are matched per server at the same level.
"""

import unittest

from citracer.analysis.boundary_contract import (
    BOUNDARY_ALIGNMENT_LEVELS,
    boundary_comparison_contract,
    define_boundary_measurement,
)
from citracer.analysis.regime import statement_temp_measurements
from citracer.comparison.account_diff import build_account_diff


def measured(kind, dimension, value, unit):
    return define_boundary_measurement(
        {"value": float(value), "unit": unit, "measurement_kind": "observed",
         "availability": "observed", "coverage_status": "complete"},
        kind, dimension,
    )


def fdw_branch(region, remote_sql, plan_path, rows, record_id):
    kind = "region_to_gac"
    return {
        "boundary_record_id": record_id,
        **boundary_comparison_contract(
            exact={"boundary_kind": kind, "region": region, "gac_plan_path": plan_path,
                   "remote_sql_hash": remote_sql},
            semantic={"boundary_kind": kind, "region": region, "source_role": "regional_coordinator"},
            rollup={"boundary_kind": kind, "region": region},
            mechanism={"boundary_kind": kind},
            branch={"boundary_kind": kind, "region": region, "remote_sql_hash": remote_sql},
        ),
        "boundary_kind": kind,
        "region": region,
        "counts": {"fdw_branch_count": 1},
        "dimensions": {"rows": measured(kind, "rows", rows, "rows"),
                       "bytes": measured(kind, "bytes", rows * 10, "bytes")},
    }


def worker_task(region, worker, shard, rows, record_id):
    kind = "worker_to_region"
    return {
        "boundary_record_id": record_id,
        **boundary_comparison_contract(
            exact={"boundary_kind": kind, "region": region, "worker": worker, "shard_id": shard},
            semantic={"boundary_kind": kind, "region": region, "source_role": "worker"},
            rollup={"boundary_kind": kind, "region": region},
            mechanism={"boundary_kind": kind},
            branch={"boundary_kind": kind, "region": region, "worker": worker},
        ),
        "boundary_kind": kind,
        "region": region,
        "dimensions": {"rows": measured(kind, "rows", rows, "rows")},
    }


def account(label, records):
    return {"account_id": label,
            "ledgers": {"dataflow": {"typed_boundaries": {"records": records}}}}


def level(diff, name):
    return diff["typed_boundaries"]["levels"][name]


class BranchAlignmentTest(unittest.TestCase):
    def test_levels_run_from_narrowest_to_broadest(self):
        self.assertEqual(BOUNDARY_ALIGNMENT_LEVELS, (
            "exact_entity", "branch_scope", "semantic_scope", "rollup_scope", "mechanism_only"))

    def test_same_branch_at_new_plan_position_is_matched_per_branch(self):
        # A Sort added on the GAC shifts both Foreign Scans one level deeper.
        before = account("before", [
            fdw_branch("eu", "events", [0, 0], 1000, "b1"),
            fdw_branch("eu", "users", [0, 1], 50, "b2"),
        ])
        after = account("after", [
            fdw_branch("eu", "events", [0, 0, 0], 400, "a1"),
            fdw_branch("eu", "users", [0, 0, 1], 50, "a2"),
        ])
        diff = build_account_diff(before, after)
        self.assertEqual(level(diff, "exact_entity")["matched_scope_count"], 0)
        branch = level(diff, "branch_scope")
        self.assertEqual(branch["matched_scope_count"], 2)
        self.assertEqual((branch["only_before"], branch["only_after"]), ([], []))
        rows = {
            scope["comparison_identity"]["remote_sql_hash"]: next(
                (c for c in scope["changes"] if c["path"] == "dimensions.rows"), None)
            for scope in branch["matched_scopes"]
        }
        self.assertEqual((rows["events"]["before"], rows["events"]["after"]), (1000, 400))
        self.assertIsNone(rows["users"])  # unchanged branch stays unchanged
        self.assertEqual(diff["summary"]["changed_boundary_branch_scope_count"], 1)

    def test_merged_branches_stay_unmatched_and_region_total_is_exact(self):
        before = account("before", [
            fdw_branch("eu", "events", [0, 0], 1000, "b1"),
            fdw_branch("eu", "users", [0, 1], 50, "b2"),
        ])
        after = account("after", [fdw_branch("eu", "joined", [0], 8, "a1")])
        diff = build_account_diff(before, after)
        branch = level(diff, "branch_scope")
        self.assertEqual(branch["matched_scope_count"], 0)
        self.assertEqual(len(branch["only_before"]), 2)
        self.assertEqual(len(branch["only_after"]), 1)
        (region,) = level(diff, "rollup_scope")["matched_scopes"]
        rows = next(c for c in region["changes"] if c["path"] == "dimensions.rows")
        self.assertEqual((rows["before"], rows["after"]), (1050, 8))

    def test_identical_remote_sql_branches_are_compared_as_one_group(self):
        # Two Foreign Scans over the same remote query (two separate CTEs).
        before = account("before", [
            fdw_branch("eu", "events", [0, 0], 1000, "b1"),
            fdw_branch("eu", "events", [0, 1], 1000, "b2"),
        ])
        after = account("after", [fdw_branch("eu", "events", [0], 1000, "a1")])
        (scope,) = level(build_account_diff(before, after), "branch_scope")["matched_scopes"]
        self.assertEqual((scope["before_record_count"], scope["after_record_count"]), (2, 1))
        rows = next(c for c in scope["changes"] if c["path"] == "dimensions.rows")
        self.assertEqual((rows["before"], rows["after"]), (2000, 1000))

    def test_worker_tasks_are_matched_per_server(self):
        before = account("before", [
            worker_task("eu", "eu-worker-1", "s1", 100, "b1"),
            worker_task("eu", "eu-worker-1", "s3", 100, "b2"),
            worker_task("eu", "eu-worker-2", "s2", 100, "b3"),
        ])
        after = account("after", [  # shards rebalanced, different shard ids
            worker_task("eu", "eu-worker-1", "s7", 50, "a1"),
            worker_task("eu", "eu-worker-2", "s8", 250, "a2"),
        ])
        diff = build_account_diff(before, after)
        self.assertEqual(level(diff, "exact_entity")["matched_scope_count"], 0)
        branch = level(diff, "branch_scope")
        per_worker = {
            scope["comparison_identity"]["worker"]: next(
                c for c in scope["changes"] if c["path"] == "dimensions.rows")
            for scope in branch["matched_scopes"]
        }
        self.assertEqual((per_worker["eu-worker-1"]["before"], per_worker["eu-worker-1"]["after"]), (200, 50))
        self.assertEqual((per_worker["eu-worker-2"]["before"], per_worker["eu-worker-2"]["after"]), (100, 250))


class StatementTempTest(unittest.TestCase):
    def test_internal_stage_roots_take_part_in_statement_maximum(self):
        def root(node_id, temp):
            return {"id": node_id, "attributes": {"properties": {
                "Node Type": "Custom Scan", "Temp Written Blocks": temp, "Temp Read Blocks": temp}}}

        measurements = statement_temp_measurements(
            root("gac", 0), [root("outer", 892)], [root("worker", 1840)], (),
            [root("stage", 18778)],
        )
        by_scope = {item["scope"]: item["temp_written_blocks"] for item in measurements}
        self.assertEqual(by_scope["coordinator_stage"], 18778)
        self.assertEqual(max(by_scope.values()), 18778)


if __name__ == "__main__":
    unittest.main()
