from __future__ import annotations

import json
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from citracer.agent.assemble import (
    gac_fdw_invocation_counts,
    gac_fdw_region,
    gac_remote_sql_by_region_and_hash,
)
from citracer.agent.citus_json import decode_explain_plan_payload
from citracer.reconstruction.intermediate_results import (
    build_citus_intermediate_lifecycle,
)
from citracer.reconstruction.logical import (
    citus_intermediate_result_refs,
    citus_internal_stage_role,
    logical_regions_from_capture,
    planned_task_count,
    region_from_operator,
)
from citracer.reconstruction.plans import plan_root


CONTRACTS = Path(__file__).parent / "contracts"


class PortabilityContractTest(unittest.TestCase):
    def load_plan(self, name: str) -> dict:
        payload = (CONTRACTS / name).read_text(encoding="utf-8")
        decoded, adapter = decode_explain_plan_payload(payload)
        self.assertIsNone(adapter)
        root = plan_root(decoded)
        self.assertIsNotNone(root)
        return root

    def test_gac_foreign_scan_shape(self) -> None:
        root = self.load_plan("gac-postgres-fdw-plan.json")

        self.assertEqual(root["Node Type"], "Foreign Scan")
        self.assertEqual(root["Citracer Branch ID"], "fdw-branch-1")
        self.assertEqual(root["Citracer Cursor Number"], 1)
        self.assertEqual(root["Schema"], "fdw_eu")
        self.assertIn("FROM public.events", root["Remote SQL"])

    def test_gac_fdw_regions_are_derived_from_captured_topology(self) -> None:
        root = self.load_plan("gac-postgres-fdw-four-region-plan.json")
        regions = frozenset({"eu", "us", "apac", "latam"})
        scans = root["Plans"]

        self.assertEqual(
            [gac_fdw_region(scan, regions) for scan in scans],
            ["eu", "us", "apac", "latam"],
        )
        self.assertEqual(sum(gac_fdw_invocation_counts(root, regions).values()), 4)
        remote_sql = gac_remote_sql_by_region_and_hash(root, regions)
        self.assertEqual({region for region, _ in remote_sql}, regions)

        # A plan label cannot introduce a region absent from the capture topology.
        self.assertEqual(gac_fdw_region(scans[-1], regions - {"latam"}), "")

    def test_logical_reconstruction_uses_captured_regions(self) -> None:
        root = self.load_plan("gac-postgres-fdw-four-region-plan.json")
        bundle = {
            "execution_context": {
                "topology": {
                    "nodes": [
                        {
                            "node_id": f"{region}-coord-1",
                            "node_role": "coordinator",
                            "logical_region": region,
                        }
                        for region in ("eu", "us", "apac", "latam")
                    ]
                }
            }
        }
        regions = logical_regions_from_capture(bundle, [])

        self.assertEqual(regions, frozenset({"eu", "us", "apac", "latam"}))
        self.assertEqual(
            [region_from_operator(scan, regions) for scan in root["Plans"]],
            ["eu", "us", "apac", "latam"],
        )
        self.assertEqual(region_from_operator(root["Plans"][-1], regions - {"latam"}), "")

    def test_regional_citus_repartition_shape(self) -> None:
        root = self.load_plan("regional-citus-repartition-plan.json")
        job = root["Distributed Query"]["Job"]

        self.assertEqual(root["Node Type"], "Custom Scan")
        self.assertEqual(root["Custom Plan Provider"], "Citus Adaptive")
        self.assertEqual(planned_task_count(root), 12)
        self.assertEqual(citus_internal_stage_role(root), "repartition_materialization")
        self.assertEqual(job["Dependent Jobs"][0]["Map Task Count"], 32)
        self.assertEqual(job["Dependent Jobs"][0]["Merge Task Count"], 12)
        self.assertEqual(job["Tuple data received from nodes"], "10 MB")

    def test_repartition_stage_under_local_wrappers(self) -> None:
        root = self.load_plan("regional-citus-repartition-plan.json")
        wrapped = {"Node Type": "Aggregate", "Plans": [
            {"Node Type": "Sort", "Plans": [root]}
        ]}
        self.assertEqual(
            citus_internal_stage_role(wrapped), "repartition_materialization"
        )

    def test_remote_plan_and_separate_subplan_do_not_classify_local_stage(self) -> None:
        remote = self.load_plan("regional-citus-repartition-plan.json")
        root = {
            "Node Type": "Custom Scan",
            "Distributed Query": {
                "Job": {"Tasks": [{"Remote Plan": remote}]},
                "Subplans": [{"Plan": remote}],
            },
            "Plans": [{"Node Type": "Aggregate", "Plans": [None]}],
        }
        self.assertEqual(citus_internal_stage_role(root), "internal_materialization")

    def test_worker_postgres_plan_shape(self) -> None:
        root = self.load_plan("worker-postgres-plan.json")

        self.assertEqual(root["Node Type"], "Seq Scan")
        self.assertEqual(root["Relation Name"], "events_128316")
        self.assertEqual(root["Actual Rows"], 7517.0)
        self.assertEqual(root["Actual Loops"], 1)
        self.assertEqual(root["Plan Width"], 24)

    def test_citus_repartition_sql_shapes(self) -> None:
        fixture = json.loads(
            (CONTRACTS / "citus-repartition-sql.json").read_text(encoding="utf-8")
        )
        producer = fixture["producer"]
        fetch = fixture["fetch"]
        consumer = fixture["consumer"]
        payloads = {
            "eu-worker-1": worker_payload(
                "eu-worker-1", "10.0.0.11", producer["sql"], pid=41
            ),
            "eu-worker-2": worker_payload(
                "eu-worker-2",
                "10.0.0.12",
                fetch["sql"],
                pid=42,
                result_observation={
                    "kind": "citus_intermediate_fetch",
                    "measurement_kind": "observed",
                    "byte_semantics": "citus_fetch_batch_materialized_bytes",
                    "batch_bytes": 8192,
                    "batch_bytes_source": "target_intermediate_file_stat",
                    "result_id_count": 2,
                    "missing_result_file_count": 0,
                },
            ),
        }

        lifecycle = build_citus_intermediate_lifecycle(
            payloads, {("eu", 9001)}, {}
        )
        refs = citus_intermediate_result_refs(consumer["sql"])

        self.assertEqual(lifecycle["producer_event_count"], 1)
        self.assertEqual(lifecycle["fetch_call_count"], 1)
        self.assertEqual(lifecycle["fragment_copy_attempt_count"], 2)
        self.assertEqual(
            [item["result_id"] for item in lifecycle["transfer_attempts"]],
            fetch["result_ids"],
        )
        self.assertEqual(
            [item["result_set_id"] for item in refs],
            ["repartition_300", "repartition_300"],
        )
        self.assertEqual(
            [item["destination_partition_id"] for item in refs], [3, 4]
        )

    @unittest.skipUnless(platform.system() == "Linux", "TCP_INFO is Linux-specific")
    def test_tcp_info_header_layout_can_be_compiled_and_checked_at_runtime(self) -> None:
        compiler = shutil.which("cc") or shutil.which("gcc")
        if compiler is None:
            self.skipTest("no C compiler available")
        source = CONTRACTS / "tcp_info_layout_probe.c"
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "tcp-info-layout-probe"
            compile_result = subprocess.run(
                [compiler, "-std=c11", "-Wall", "-Werror", str(source), "-o", str(binary)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)
            runtime_result = subprocess.run(
                [str(binary)], check=False, capture_output=True, text=True
            )
            self.assertEqual(runtime_result.returncode, 0, runtime_result.stderr)
            self.assertRegex(
                runtime_result.stdout,
                r"struct_size=\d+ required_size=\d+ bytes_received_offset=\d+",
            )


def worker_payload(
    node_id: str,
    endpoint: str,
    query: str,
    *,
    pid: int,
    result_observation: dict | None = None,
) -> dict:
    return {
        "node": {
            "node_id": node_id,
            "node_role": "worker",
            "logical_region": "eu",
            "database_endpoint": endpoint,
        },
        "plan_documents": [
            {
                "capture_role": "citus_transfer",
                "pid": pid,
                "global_pid": 9001,
                "started_at_unix": 10.0,
                "completed_at_unix": 10.1,
                "timing_source": "postgres_executor_hook_interval",
                "plan": {"Query Text": query},
                "result_observation": result_observation or {},
            }
        ],
    }


if __name__ == "__main__":
    unittest.main()
