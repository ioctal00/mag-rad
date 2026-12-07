import unittest

from citracer.agent.assemble import gac_fdw_region, gac_remote_sql_by_region_and_hash
from citracer.reconstruction.fdw_identity import fdw_branch_regions
from citracer.reconstruction.plans import correlation_sql_hash


class FDWIdentityTest(unittest.TestCase):
    def test_endpoint_overrides_misleading_schema_and_preserves_branch_identity(self):
        nodes = [{"node_role": "coordinator", "logical_region": "eu",
                  "database_endpoint": "10.0.0.1"}]
        observation = {"fdw_branches": [
            {"branch_id": branch, "remote_address": "10.0.0.1", "remote_port": 5432}
            for branch in ("a", "b")
        ]}
        regions = fdw_branch_regions(observation, nodes)
        self.assertEqual(regions, {"a": "eu", "b": "eu"})
        op = {"Citracer Branch ID": "a", "Schema": "us_data",
              "Remote SQL": "SELECT n FROM neutral_schema.example"}
        self.assertEqual(gac_fdw_region(op, frozenset({"eu", "us"}), regions), "eu")
        self.assertEqual(gac_remote_sql_by_region_and_hash(
            {"Plan": op}, frozenset({"eu", "us"}), regions),
            {("eu", correlation_sql_hash(op["Remote SQL"])): op["Remote SQL"]})

    def test_ambiguous_endpoint_never_falls_back_to_schema(self):
        nodes = [{"node_role": "coordinator", "logical_region": region,
                  "database_endpoint": "10.0.0.1"} for region in ("eu", "us")]
        observation = {"fdw_branches": [
            {"branch_id": "a", "remote_address": "10.0.0.1", "remote_port": 5432}
        ]}
        regions = fdw_branch_regions(observation, nodes)
        self.assertEqual(regions, {"a": ""})
        self.assertEqual(gac_fdw_region(
            {"Citracer Branch ID": "a", "Schema": "eu_data"},
            frozenset({"eu", "us"}), regions), "")

    def test_ports_roles_and_conflicting_branch_observations(self):
        nodes = [
            {"node_role": "coordinator", "logical_region": "eu", "database_endpoint": "10.0.0.1:5433"},
            {"node_role": "worker", "logical_region": "us", "database_endpoint": "10.0.0.1:5432"},
        ]
        good = {"branch_id": "a", "remote_address": "10.0.0.1", "remote_port": 5433}
        bad = {**good, "remote_port": 5432}
        self.assertEqual(fdw_branch_regions({"fdw_branches": [good]}, nodes), {"a": "eu"})
        self.assertEqual(fdw_branch_regions({"fdw_branches": [good, bad]}, nodes), {"a": ""})
        self.assertEqual(fdw_branch_regions({"fdw_branches": [bad]}, nodes), {"a": ""})

    def test_legacy_no_branch_evidence_retains_name_fallback(self):
        regions = fdw_branch_regions({"fdw_branches": [{"branch_id": "a", "bytes_received": 10}]}, [])
        self.assertEqual(regions, {})
        self.assertEqual(gac_fdw_region(
            {"Schema": "eu_data", "Citracer Branch ID": "a"}, frozenset({"eu"}), regions), "eu")
        self.assertEqual(gac_fdw_region(
            {"Schema": "eu_data"}, frozenset({"eu"}), fdw_branch_regions({}, [])), "eu")
