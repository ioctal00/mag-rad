from __future__ import annotations

import unittest

from citracer.reconstruction.intermediate_graph import build_intermediate_result_graph, coordinator_consumer_reads


class IntermediateResultGraphTest(unittest.TestCase):
    def test_coordinator_reader_requires_owned_task_and_local_function_arguments(self):
        nodes = {
            "task": {"kind": "coordinator_task_execution", "attributes": {
                "region": "eu", "coordinator_host": "eu-coord"}},
            "reader": {"kind": "regional_operator", "attributes": {"properties": {
                "Node Type": "Function Scan", "Actual Rows": 4, "Actual Loops": 2,
                "Function Call": "read_intermediate_results('{repartition_10_1_0}'::text[], 'binary')"}}},
        }
        edges = [
            {"source": "regional", "target": "task", "relation": "coordinator_task_execution"},
            {"source": "task", "target": "reader", "relation": "coordinator_task_plan"},
        ]
        reads = coordinator_consumer_reads({"edges": edges}, nodes)
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0]["result_ids"], ["repartition_10_1_0"])
        self.assertEqual(reads[0]["consumer_node_role"], "regional_coordinator")
        self.assertEqual(reads[0]["consumer_worker_host"], "eu-coord")
        self.assertEqual(coordinator_consumer_reads({"edges": edges[1:]}, nodes), [])
        nodes["reader"]["attributes"]["properties"]["Function Call"] = "some_function()"
        self.assertEqual(coordinator_consumer_reads({"edges": edges}, nodes), [])

    def test_links_fragment_transfer_replica_and_consumer_read(self) -> None:
        operator_graph = {
            "nodes": [
                {"id": "join", "kind": "worker_operator", "attributes": {"properties": {}}},
                {"id": "sort", "kind": "worker_operator", "attributes": {"properties": {}}},
                {
                    "id": "execution:1",
                    "kind": "worker_execution",
                    "attributes": {
                        "started_at_unix": 11.0,
                        "finished_at_unix": 12.0,
                    },
                },
                {
                    "id": "reader",
                    "kind": "worker_operator",
                    "attributes": {
                        "properties": {
                            "Node Type": "Function Scan",
                            "Actual Rows": 10,
                            "Actual Loops": 3,
                            "Temp Written Blocks": 4,
                        }
                    },
                },
            ],
            "edges": [
                {"source": "join", "target": "sort", "relation": "plan_child"},
                {"source": "sort", "target": "reader", "relation": "plan_child"},
            ],
        }
        lifecycle = {
            "result_sets": [
                {
                    "region": "eu",
                    "result_set_id": "repartition_10",
                    "input_name": "events",
                    "producer_event_count": 1,
                    "producer_timing": {"finished_at_unix": 10.0},
                    "evidence_refs": ["producer:1"],
                }
            ],
            "produced_fragments": [
                {
                    "produced_fragment_id": "fragment:1",
                    "region": "eu",
                    "result_set_id": "repartition_10",
                    "result_id": "repartition_10_1_0",
                    "source_node_id": "eu-worker-2",
                    "target_node_id": "eu-worker-1",
                    "destination_partition_id": 0,
                    "rows": {
                        "availability": "observed",
                        "value": 10,
                        "unit": "rows",
                    },
                    "bytes": {
                        "availability": "observed",
                        "value": 4096,
                        "unit": "bytes",
                    },
                }
            ],
            "transfer_attempts": [
                {
                    "transfer_attempt_id": "attempt:1",
                    "fetch_call_id": "fetch:1",
                    "produced_fragment_id": "fragment:1",
                    "region": "eu",
                    "result_set_id": "repartition_10",
                    "result_id": "repartition_10_1_0",
                    "source_node_id": "eu-worker-2",
                    "target_node_id": "eu-worker-1",
                    "destination_partition_id": 0,
                }
            ],
            "target_replica_batches": [
                {
                    "transfer_batch_id": "batch:1",
                    "fetch_call_id": "fetch:1",
                    "region": "eu",
                    "result_set_id": "repartition_10",
                    "result_ids": ["repartition_10_1_0"],
                    "target_node_id": "eu-worker-1",
                    "destination_partition_ids": [0],
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 4096,
                        "unit": "bytes",
                        "measurement_kind": "observed",
                        "semantics": "citus_fetch_batch_materialized_bytes",
                    },
                }
            ],
            "materialized_replicas": [
                {
                    "materialized_replica_id": "replica:1",
                    "region": "eu",
                    "result_set_id": "repartition_10",
                    "result_id": "repartition_10_1_0",
                    "target_node_id": "eu-worker-1",
                    "transfer_attempt_ids": ["attempt:1"],
                }
            ],
        }
        stage_view = {
            "stages": [
                {
                    "stage_id": "stage:1",
                    "region": "eu",
                    "planner_counts": {
                        "task_count": 1,
                        "map_task_count": 1,
                        "merge_task_count": 1,
                    },
                    "phases": [
                        {
                            "kind": "partition_exchange",
                            "exchange_channels": [
                                {
                                    "reader_bindings": [
                                        {
                                            "channel_id": "channel:1",
                                            "result_set_id": "repartition_10",
                                            "result_ids": ["repartition_10_1_0"],
                                            "source_partition_ids": [1],
                                            "destination_partition_id": 0,
                                            "consumer_worker_host": "eu-worker-1",
                                            "consumer_execution_node_id": "execution:1",
                                            "reader_operator_node_id": "reader",
                                            "association_basis": "function_scan_call",
                                        }
                                    ]
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        graph = build_intermediate_result_graph(operator_graph, stage_view, lifecycle)

        self.assertEqual(graph["summary"]["consumer_read_count"], 1)
        self.assertEqual(graph["summary"]["consumer_function_scan_count"], 1)
        self.assertEqual(graph["summary"]["consumer_call_count"], 3)
        self.assertEqual(graph["summary"]["consumer_result_binding_count"], 1)
        self.assertEqual(graph["summary"]["unique_consumed_fragment_count"], 1)
        self.assertEqual(graph["summary"]["repartition_stage_count"], 1)
        self.assertEqual(graph["summary"]["expected_repartition_stage_count"], 1)
        self.assertEqual(graph["summary"]["producer_statement_count"], 1)
        self.assertEqual(graph["summary"]["expected_producer_statement_count"], 1)
        self.assertEqual(graph["summary"]["logical_fragment_count"], 1)
        self.assertEqual(graph["summary"]["potential_fragment_slot_count"], 1)
        self.assertEqual(graph["summary"]["fetch_call_count"], 1)
        self.assertEqual(graph["summary"]["fragment_copy_attempt_count"], 1)
        self.assertEqual(graph["summary"]["unique_fragment_copy_count"], 1)
        self.assertEqual(graph["summary"]["transfer_attempt_count"], 1)
        self.assertEqual(graph["summary"]["remote_transfer_count"], 1)
        self.assertEqual(graph["summary"]["local_transfer_count"], 0)
        self.assertEqual(graph["summary"]["remote_fragment_fraction"], 1.0)
        self.assertEqual(graph["summary"]["target_partition_count"], 1)
        self.assertEqual(graph["summary"]["target_fanin_isf"], 0.0)
        self.assertEqual(graph["summary"]["orphan_fragment_count"], 0)
        self.assertEqual(graph["summary"]["unresolved_fetch_count"], 0)
        self.assertEqual(graph["summary"]["retry_fragment_copy_count"], 0)
        self.assertEqual(graph["summary"]["intermediate_lifetime_ms"], 2000.0)
        self.assertEqual(graph["summary"]["fragment_size_observed_count"], 1)
        self.assertEqual(graph["summary"]["repartition_transfer_bytes"], 4096)
        self.assertEqual(
            graph["summary"]["repartition_transfer_bytes_availability"],
            "complete",
        )
        self.assertEqual(
            graph["summary"]["repartition_transfer_batch_byte_coverage"],
            {"observed": 1, "expected": 1, "status": "complete"},
        )
        self.assertEqual(graph["transfer_matrix"]["default_unit"], "logical_fragments")
        self.assertEqual(
            graph["transfer_matrix"]["cells"][0]["logical_fragment_count"], 1
        )
        self.assertEqual(graph["transfer_matrix"]["cells"][0]["fetch_call_count"], 1)
        self.assertEqual(
            graph["transfer_matrix"]["cells"][0]["bytes"]["value"], 4096
        )
        self.assertEqual(
            graph["transfer_matrix"]["cells"][0]["bytes"]["availability"],
            "complete",
        )
        self.assertEqual(graph["schema_version"], "citracer-intermediate-result-graph-v3")
        self.assertEqual(len(graph["target_partitions"]), 1)
        target = graph["target_partitions"][0]
        self.assertEqual(target["target_node_id"], "eu-worker-1")
        self.assertEqual(target["destination_partition_id"], 0)
        self.assertEqual(target["fragment_count"], 1)
        self.assertEqual(target["consumer_read_count"], 1)
        self.assertEqual(target["inputs"][0]["fragment_count"], 1)
        self.assertEqual(target["consumer_plan"]["join_operator_node_ids"], ["join"])
        self.assertEqual(target["consumer_plan"]["reader_operator_node_ids"], ["reader"])
        read = next(node for node in graph["nodes"] if node["kind"] == "consumer_read")
        self.assertEqual(read["attributes"]["rows"]["effective_rows_total"], 30)
        self.assertEqual(read["attributes"]["parent_operator_node_ids"], ["sort"])
        self.assertEqual(read["attributes"]["ancestor_join_operator_node_ids"], ["join"])
        relations = {edge["relation"] for edge in graph["edges"]}
        self.assertEqual(
            relations,
            {
                "contains_fragment",
                "transferred_by",
                "member_of_transfer_batch",
                "materializes",
                "delivers_replica",
                "loaded_into_tuplestore",
                "emits_function_scan_tuples",
            },
        )
        self.assertTrue(
            all(
                edge["attributes"]["evidence_kind"]
                in {"engine_contract", "sql_signature_inferred"}
                and edge["attributes"]["availability"] == "observed"
                for edge in graph["edges"]
            )
        )

    def test_legacy_stage_lifecycle_remains_usable_without_invented_fragments(self) -> None:
        operator_graph = {
            "nodes": [
                {
                    "id": "reader",
                    "kind": "worker_operator",
                    "attributes": {
                        "properties": {
                            "Node Type": "Function Scan",
                            "Actual Rows": 5,
                            "Actual Loops": 2,
                        }
                    },
                }
            ],
            "edges": [],
        }
        stage_view = {
            "stages": [
                {
                    "stage_id": "stage:legacy",
                    "region": "eu",
                    "phases": [
                        {
                            "kind": "partition_exchange",
                            "artifact_lifecycle": {
                                "result_sets": [
                                    {
                                        "region": "eu",
                                        "result_set_id": "repartition_10",
                                    }
                                ],
                                "target_replica_batches": [
                                    {
                                        "transfer_batch_id": "batch:1",
                                        "region": "eu",
                                        "result_set_id": "repartition_10",
                                        "target_node_id": "eu-worker-1",
                                    }
                                ],
                            },
                            "exchange_channels": [
                                {
                                    "channel_id": "channel:legacy",
                                    "result_set_id": "repartition_10",
                                    "consumer_execution_node_ids": ["execution:1"],
                                    "consumer_worker_hosts": ["eu-worker-1"],
                                    "reader_operator_node_ids": ["reader"],
                                    "artifact_lifecycle": {
                                        "target_local_replicas": {
                                            "transfer_batch_ids": ["batch:1"]
                                        }
                                    },
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        graph = build_intermediate_result_graph(operator_graph, stage_view, None)

        self.assertEqual(graph["summary"]["produced_fragment_count"], 0)
        self.assertEqual(graph["summary"]["materialized_replica_count"], 1)
        self.assertEqual(graph["summary"]["consumer_read_count"], 1)
        self.assertEqual(graph["issues"][0]["code"], "aggregate_legacy_intermediate_lifecycle")
        self.assertIn(
            "loaded_into_tuplestore", {edge["relation"] for edge in graph["edges"]}
        )


if __name__ == "__main__":
    unittest.main()
