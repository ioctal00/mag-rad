from __future__ import annotations

import unittest

from citracer.reconstruction.distributed_stages import (
    build_distributed_stage_view,
    channel_transfer_bytes,
    classify_worker_execution,
)


class DistributedStageViewTest(unittest.TestCase):
    def test_reader_plan_is_sufficient_with_query_text_disabled(self) -> None:
        nodes = {
            "join": {"attributes": {"properties": {"Node Type": "Nested Loop"}}},
            "reader": {"attributes": {"properties": {
                "Node Type": "Function Scan",
                "Function Call": "read_intermediate_results('{repartition_10_1_2,repartition_10_3_2}'::text[], 'binary')",
                "Actual Rows": 12, "Actual Loops": 1,
            }}},
        }
        outgoing = {
            "execution": [{"relation": "actual_worker_plan", "target": "join"}],
            "join": [{"relation": "plan_child", "target": "reader"}],
        }
        result = classify_worker_execution(
            {"id": "execution", "attributes": {"query_text": ""}},
            outgoing=outgoing, nodes=nodes,
        )
        self.assertEqual(result["phase_kind"], "partition_consumer")
        self.assertEqual(result["source_partition_ids"], [1, 3])
        self.assertEqual(result["destination_partition_ids"], [2])
        self.assertEqual(result["local_join_algorithms"], ["Nested Loop"])
        self.assertEqual(result["reader_bindings"][0]["association_basis"], "function_scan_call")

        nodes["reader"]["attributes"]["properties"] = {
            "Node Type": "Seq Scan", "Filter": "label = 'repartition_10_1_2'"
        }
        result = classify_worker_execution(
            {"id": "execution", "attributes": {}}, outgoing=outgoing, nodes=nodes,
        )
        self.assertNotEqual(result["phase_kind"], "partition_consumer")

    def test_assigns_direct_fetch_bytes_only_to_an_exclusive_channel(self) -> None:
        measurement = channel_transfer_bytes(
            [
                {
                    "result_set_ids": ["repartition_10"],
                    "destination_partition_ids": [3],
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 8192,
                    },
                }
            ],
            result_set_id="repartition_10",
            destination_partition_id=3,
        )

        self.assertEqual(measurement["availability"], "complete")
        self.assertEqual(measurement["value"], 8192)
        self.assertEqual(
            measurement["semantics"], "citus_fetch_batch_materialized_bytes"
        )

    def test_does_not_split_a_mixed_fetch_batch_between_channels(self) -> None:
        measurement = channel_transfer_bytes(
            [
                {
                    "result_set_ids": ["repartition_10", "repartition_11"],
                    "destination_partition_ids": [3],
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 8192,
                    },
                }
            ],
            result_set_id="repartition_10",
            destination_partition_id=3,
        )

        self.assertEqual(measurement["availability"], "unavailable")
        self.assertIsNone(measurement["value"])

    def test_scopes_structurally_identical_stages_to_regional_execution(self) -> None:
        stage_properties = {
            "Node Type": "Custom Scan",
            "Custom Plan Provider": "Citus Adaptive",
            "Distributed Query": {"Job": {"Task Count": 4}},
        }
        graph = {
            "nodes": [
                {
                    "id": "execution:eu",
                    "kind": "regional_execution",
                    "attributes": {"region": "eu"},
                },
                {
                    "id": "execution:us",
                    "kind": "regional_execution",
                    "attributes": {"region": "us"},
                },
                {
                    "id": "stage:eu",
                    "kind": "regional_operator",
                    "attributes": {
                        "region": "eu",
                        "citus_stage_role": "repartition_materialization",
                        "properties": stage_properties,
                    },
                },
                {
                    "id": "stage:us",
                    "kind": "regional_operator",
                    "attributes": {
                        "region": "us",
                        "citus_stage_role": "repartition_materialization",
                        "properties": stage_properties,
                    },
                },
                {"id": "worker:eu", "kind": "worker_execution", "attributes": {}},
                {"id": "worker:us", "kind": "worker_execution", "attributes": {}},
            ],
            "edges": [
                {
                    "source": "execution:eu",
                    "target": "stage:eu",
                    "relation": "citus_internal_stage_plan",
                },
                {
                    "source": "execution:us",
                    "target": "stage:us",
                    "relation": "citus_internal_stage_plan",
                },
                {
                    "source": "stage:eu",
                    "target": "worker:eu",
                    "relation": "repartition_stage_worker_execution",
                    "attributes": {"regional_execution_id": "execution:eu"},
                },
                {
                    "source": "stage:us",
                    "target": "worker:us",
                    "relation": "repartition_stage_worker_execution",
                    "attributes": {"regional_execution_id": "execution:us"},
                },
            ],
        }

        view = build_distributed_stage_view(graph)

        self.assertEqual(view["stage_count"], 2)
        self.assertEqual(len({stage["stage_id"] for stage in view["stages"]}), 2)
        self.assertEqual({stage["region"] for stage in view["stages"]}, {"eu", "us"})


if __name__ == "__main__":
    unittest.main()
