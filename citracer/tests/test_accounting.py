from __future__ import annotations

import unittest
from copy import deepcopy

from citracer.analysis.accounting import account_comparison_groups, build_execution_account
from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.core.model import TraceContractError
from citracer.reconstruction.intermediate_graph import summarize_lineage
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class ExecutionAccountTest(unittest.TestCase):
    def test_repartition_target_count_includes_worker_and_coordinator_placements(
        self,
    ) -> None:
        nodes = []
        for destination in range(12):
            role = "coordinator" if destination in {2, 5, 8, 11} else "worker"
            nodes.append(
                {
                    "id": f"attempt:{destination}",
                    "kind": "transfer_attempt",
                    "attributes": {
                        "region": "eu",
                        "target_node_id": (
                            "eu-coordinator" if role == "coordinator" else "eu-worker-1"
                        ),
                        "target_node_role": role,
                        "destination_partition_id": destination,
                    },
                }
            )

        summary = summarize_lineage(nodes, [], {"stages": []}, [])[
            "metrics"
        ]

        self.assertEqual(summary["target_partition_count"], 12)
        self.assertEqual(summary["worker_target_partition_count"], 8)
        self.assertEqual(summary["coordinator_target_partition_count"], 4)

    def test_account_keeps_wall_time_and_elapsed_occupancy_separate(self) -> None:
        account = build_execution_account(build_trace_document(trace_bundle()))

        self.assertEqual(account["schema"], "citracer-execution-account")
        self.assertEqual(account["contract_status"], "evolving")
        self.assertEqual(
            account["ledgers"]["wall_clock"]["end_to_end_ms"]["value"],
            25.0,
        )
        worker_work = account["ledgers"]["elapsed_occupancy"]["scopes"][
            "worker_tasks"
        ]["summed_statement_elapsed_ms"]
        worker_wall = account["ledgers"]["wall_clock"]["scopes"][
            "worker_tasks"
        ]["occupied_span_ms"]
        self.assertEqual(worker_work["unit"], "milliseconds")
        self.assertEqual(worker_wall["unit"], "milliseconds")
        self.assertIn(
            "can exceed occupied wall time",
            account["ledgers"]["elapsed_occupancy"]["semantics"],
        )
        self.assertIn(
            "not query-attributed CPU work",
            account["ledgers"]["elapsed_occupancy"]["semantics"],
        )

    def test_account_preserves_dataflow_units_and_measurement_kind(self) -> None:
        account = build_execution_account(build_trace_document(trace_bundle()))
        values = account["ledgers"]["dataflow"]["values"]

        payload = values["worker_to_region_task_payload_bytes"]
        self.assertEqual(payload["unit"], "bytes")
        self.assertEqual(payload["availability"], "observed")
        self.assertEqual(
            payload["metric_definition_id"],
            "metric_catalog.worker_to_region_task_payload_bytes.v1",
        )
        self.assertEqual(
            payload["payload_semantics"],
            "citus_tuple_data_received_result_field",
        )
        self.assertIn(payload["measurement_kind"], {"observed", "derived"})
        self.assertNotIn("percentage", account["ledgers"]["wall_clock"])
        self.assertEqual(
            account["ledgers"]["dataflow"]["aggregation"],
            "sum_only_over_nonduplicated_typed_boundaries",
        )

    def test_account_builds_nonduplicated_typed_boundaries_from_canonical_edges(
        self,
    ) -> None:
        account = build_execution_account(build_trace_document(trace_bundle()))
        boundaries = account["ledgers"]["dataflow"]["typed_boundaries"]

        self.assertEqual(len(boundaries["records"]), 3)
        self.assertTrue(
            all(record["relation_refs"] for record in boundaries["records"])
        )
        self.assertTrue(
            all(record["comparison_keys"] for record in boundaries["records"])
        )
        self.assertTrue(
            all(record["comparison_identities"] for record in boundaries["records"])
        )
        self.assertTrue(
            all(
                set(record["comparison_levels"])
                == {
                    "exact_entity",
                    "branch_scope",
                    "semantic_scope",
                    "rollup_scope",
                    "mechanism_only",
                }
                for record in boundaries["records"]
            )
        )
        region_to_gac = boundaries["rollups"]["region_to_gac"]
        worker_to_region = boundaries["rollups"]["worker_to_region"]
        self.assertEqual(region_to_gac["record_count"], 1)
        self.assertEqual(region_to_gac["dimensions"]["rows"]["value"], 10)
        self.assertEqual(worker_to_region["record_count"], 2)
        self.assertEqual(worker_to_region["dimensions"]["rows"]["value"], 10)
        self.assertEqual(worker_to_region["dimensions"]["bytes"]["value"], 1600)
        self.assertEqual(
            region_to_gac["dimensions"]["bytes"]["metric_definition_id"],
            "fdw.application_stream_received_bytes.v1",
        )
        self.assertEqual(
            region_to_gac["dimensions"]["bytes"]["payload_semantics"],
            "postgres_stream_including_tls_framing",
        )
        self.assertEqual(
            worker_to_region["dimensions"]["bytes"]["metric_definition_id"],
            "citus.task_result_payload_bytes.v1",
        )
        self.assertEqual(
            region_to_gac["source_target_pairs"][0]["source"],
            "eu:regional_coordinator",
        )
        self.assertEqual(region_to_gac["source_target_pairs"][0]["target"], "gac")
        self.assertTrue(
            all(
                item["target"] == "eu:regional_coordinator"
                for item in worker_to_region["source_target_pairs"]
            )
        )
        self.assertNotIn("worker_backend_to_citus_task", boundaries["rollups"])

        reconciliation = account["ledgers"]["dataflow"]["reconciliation"]
        self.assertEqual(reconciliation["authority"], "typed_boundary_records")
        self.assertEqual(reconciliation["status"], "consistent")
        statuses = {
            (item["boundary_kind"], item["dimension"]): item["status"]
            for item in reconciliation["checks"]
        }
        self.assertEqual(statuses[("region_to_gac", "rows")], "reconciled")
        self.assertEqual(statuses[("worker_to_region", "bytes")], "reconciled")

    def test_account_rejects_duplicate_boundary_relation_reference(self) -> None:
        document = build_trace_document(trace_bundle())
        relations = document["canonical_trace"]["relation_evidence"]
        duplicate = deepcopy(
            next(
                relation
                for relation in relations
                if relation.get("relation") == "dispatches_to"
            )
        )
        relations.append(duplicate)

        with self.assertRaisesRegex(
            TraceContractError, "duplicate typed-boundary relation_ref"
        ):
            build_execution_account(document)

    def test_region_to_gac_account_preserves_fdw_fetch_batch_profile(self) -> None:
        bundle = trace_bundle()
        bundle["gac_plan"]["Plan"]["Plans"][0]["Citracer Branch ID"] = (
            "fdw-branch-1"
        )
        bundle["gac_network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "availability": "observed",
            "byte_semantics": "tcp_application_stream_bytes",
            "coverage": {"status": "complete"},
            "total_bytes_received": 1000,
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "cursor_number": 1,
                    "fetch_size": 100,
                    "fetch_batch_count": 2,
                    "availability": "observed",
                    "coverage": {"status": "complete"},
                    "bytes_received": 1000,
                }
            ],
            "reconciliation": {
                "branch_bytes_received": 1000,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }

        account = build_execution_account(build_trace_document(bundle))
        boundaries = account["ledgers"]["dataflow"]["typed_boundaries"]
        branch = next(
            record
            for record in boundaries["records"]
            if record["boundary_kind"] == "region_to_gac"
        )
        rollup = boundaries["rollups"]["region_to_gac"]

        self.assertEqual(branch["parameters"]["configured_fetch_size_rows"], 100)
        self.assertEqual(branch["dimensions"]["fetch_batches"]["value"], 2)
        self.assertEqual(
            rollup["dimensions"]["fetch_batches"]["metric_definition_id"],
            "fdw.fetch_batch_count.v1",
        )
        self.assertEqual(
            rollup["dimensions"]["rows_per_fetch_batch"]["value"], 5
        )
        self.assertEqual(
            rollup["dimensions"]["application_stream_bytes_per_fetch_batch"][
                "value"
            ],
            500,
        )

    def test_region_to_gac_separates_fetched_rows_and_local_rescan_replay(self) -> None:
        from citracer.analysis.trace_ir import build_tir

        bundle = trace_bundle()
        foreign_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        foreign_scan["Actual Rows"] = 100
        foreign_scan["Actual Loops"] = 20
        foreign_scan["Citracer Exact Rows"] = 2000
        foreign_scan["Citracer Exact Loops"] = 20
        foreign_scan["Citracer Branch ID"] = "fdw-branch-1"
        bundle["gac_network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "availability": "observed",
            "byte_semantics": "tcp_application_stream_bytes",
            "coverage": {"status": "complete"},
            "total_bytes_received": 4096,
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "cursor_number": 1,
                    "fetch_size": 1000,
                    "fetch_batch_count": 1,
                    "fetched_rows": 100,
                    "rescan_count": 19,
                    "local_rescan_count": 19,
                    "availability": "observed",
                    "coverage": {"status": "complete"},
                    "bytes_received": 4096,
                }
            ],
            "reconciliation": {
                "branch_bytes_received": 4096,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }

        document = build_trace_document(bundle)
        account = build_execution_account(document)
        boundaries = account["ledgers"]["dataflow"]["typed_boundaries"]
        branch = next(
            record
            for record in boundaries["records"]
            if record["boundary_kind"] == "region_to_gac"
        )
        rollup = boundaries["rollups"]["region_to_gac"]

        self.assertEqual(branch["dimensions"]["rows"]["value"], 2000)
        self.assertEqual(branch["dimensions"]["fetched_rows"]["value"], 100)
        self.assertEqual(branch["counts"]["local_rescan_count"], 19)
        self.assertAlmostEqual(
            rollup["dimensions"]["fetched_rows_per_fetch_batch"]["value"], 100.0
        )
        self.assertAlmostEqual(
            rollup["dimensions"]["replay_factor"]["value"], 20.0
        )

        tables = build_tir(document)
        path = tables["paths"][0]
        self.assertEqual(path["fdw_emitted_rows"], 2000)
        self.assertEqual(path["fetched_rows"], 100)
        self.assertEqual(path["local_rescan_count"], 19)
        self.assertAlmostEqual(path["fetch_utilization"], 0.10)
        self.assertAlmostEqual(path["replay_factor"], 20.0)

    def test_account_reports_metric_mismatch_without_replacing_edge_total(
        self,
    ) -> None:
        document = build_trace_document(trace_bundle())
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "region_to_gac_rows"
        )
        metric["value"] = 999

        account = build_execution_account(document)
        dataflow = account["ledgers"]["dataflow"]
        check = next(
            item
            for item in dataflow["reconciliation"]["checks"]
            if item["metric_id"] == "region_to_gac_rows"
        )

        self.assertEqual(dataflow["reconciliation"]["status"], "mismatch")
        self.assertEqual(check["status"], "mismatch")
        self.assertEqual(check["absolute_delta"], 989)
        self.assertEqual(
            dataflow["typed_boundaries"]["rollups"]["region_to_gac"][
                "dimensions"
            ]["rows"]["value"],
            10,
        )

    def test_region_to_gac_rows_are_loop_aware_operator_emissions(self) -> None:
        bundle = trace_bundle()
        foreign_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        foreign_scan["Actual Rows"] = 7
        foreign_scan["Actual Loops"] = 3

        document = build_trace_document(bundle)
        account = build_execution_account(document)
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "region_to_gac_rows"
        )
        boundary_rows = account["ledgers"]["dataflow"]["typed_boundaries"][
            "rollups"
        ]["region_to_gac"]["dimensions"]["rows"]

        self.assertEqual(metric["value"], 21)
        self.assertEqual(boundary_rows["value"], 21)
        self.assertEqual(
            account["ledgers"]["dataflow"]["reconciliation"]["status"],
            "consistent",
        )

    def test_coordinator_account_uses_statement_roots_and_boundary_identity(self) -> None:
        account = build_execution_account(build_trace_document(trace_bundle()))
        coordinators = account["ledgers"]["coordinators"]

        gac = coordinators["gac"]
        self.assertEqual(gac["plan_count"], 1)
        self.assertEqual(gac["fdw_branch_count"], 1)
        self.assertEqual(gac["statement_elapsed_ms"]["value"], 25)
        self.assertEqual(gac["root_output_rows"]["value"], 5)
        self.assertEqual(gac["root_output_rows"]["measurement_kind"], "derived")
        self.assertEqual(
            gac["statement_root_resources"]["temp_written_blocks"]["value"],
            0,
        )
        self.assertEqual(
            gac["statement_root_resources"]["temp_written_blocks"][
                "measurement_kind"
            ],
            "derived",
        )
        self.assertEqual(
            gac["operator_evidence"]["candidate_blocking_operator_count"],
            1,
        )
        gac_plan = next(iter(gac["plans"].values()))
        self.assertEqual(gac_plan["root_inclusive_time_ms"]["value"], 25)
        self.assertEqual(gac_plan["root_output_rows"]["value"], 5)
        self.assertNotIn("summed_operator_time_ms", gac_plan)

        regional = next(iter(coordinators["regional"].values()))
        self.assertEqual(regional["identity"]["region"], "eu")
        self.assertEqual(regional["planned_task_count"], 2)
        self.assertEqual(regional["observed_task_boundary_count"], 2)
        self.assertEqual(
            set(regional["comparison_keys"]),
            {
                "exact_entity",
                "semantic_scope",
                "rollup_scope",
                "mechanism_only",
            },
        )
        self.assertEqual(
            regional["incoming_task_boundaries"]["dimensions"]["bytes"]["value"],
            1600,
        )
        self.assertEqual(
            regional["outgoing_gac_boundaries"]["dimensions"]["rows"]["value"],
            10,
        )
        self.assertEqual(
            coordinators["by_region"]["eu"]["statement_elapsed_distribution_ms"][
                "aggregation_law"
            ],
            "distribution_not_sum",
        )
        self.assertEqual(
            coordinators["by_region"]["eu"]["root_output_rows"]["value"],
            10,
        )
        self.assertEqual(
            coordinators["by_region"]["eu"]["root_output_rows"][
                "measurement_kind"
            ],
            "derived",
        )

    def test_coordinator_account_retains_sort_hash_and_root_temp_evidence(self) -> None:
        bundle = trace_bundle()
        root = bundle["gac_plan"]["Plan"]
        foreign_scan = root["Plans"][0]
        root["Temp Written Blocks"] = 16
        root["Temp Read Blocks"] = 4
        root["Plans"] = [
            {
                "Node Type": "Sort",
                "Actual Rows": 10,
                "Actual Total Time": 22,
                "Sort Method": "external merge",
                "Sort Space Used": 512,
                "Plans": [
                    {
                        "Node Type": "Hash Join",
                        "Actual Rows": 10,
                        "Actual Total Time": 21,
                        "Plans": [
                            foreign_scan,
                            {
                                "Node Type": "Hash",
                                "Actual Rows": 10,
                                "Actual Total Time": 2,
                                "Hash Batches": 4,
                                "Peak Memory Usage": 128,
                            },
                        ],
                    }
                ],
            }
        ]

        coordinators = build_execution_account(build_trace_document(bundle))["ledgers"][
            "coordinators"
        ]
        resources = coordinators["gac"]["statement_root_resources"]
        evidence = coordinators["gac"]["operator_evidence"]

        self.assertEqual(resources["temp_written_blocks"]["value"], 16)
        self.assertEqual(resources["temp_read_blocks"]["value"], 4)
        self.assertEqual(resources["statements_with_temp_writes"], 1)
        self.assertEqual(evidence["sort_operator_count"], 1)
        self.assertEqual(evidence["external_sort_operator_count"], 1)
        self.assertEqual(evidence["max_sort_space_kb"]["value"], 512)
        self.assertEqual(evidence["hash_operator_count"], 2)
        self.assertEqual(evidence["multi_batch_hash_operator_count"], 1)
        self.assertEqual(evidence["max_hash_batches"]["value"], 4)
        self.assertEqual(evidence["max_hash_memory_kb"]["value"], 128)
        self.assertEqual(evidence["candidate_blocking_operator_count"], 2)

    def test_repartition_batch_bytes_are_not_repeated_for_each_fragment_binding(
        self,
    ) -> None:
        nodes = [
            {
                "id": "attempt:1",
                "kind": "transfer_attempt",
                "attributes": {
                    "region": "eu",
                    "source_node_id": "eu-worker-1",
                    "target_node_id": "eu-worker-2",
                },
            },
            {
                "id": "attempt:2",
                "kind": "transfer_attempt",
                "attributes": {
                    "region": "eu",
                    "source_node_id": "eu-worker-1",
                    "target_node_id": "eu-worker-2",
                },
            },
            {
                "id": "batch:1",
                "kind": "transfer_batch",
                "attributes": {
                    "region": "eu",
                    "fetch_call_id": "fetch:1",
                    "target_node_id": "eu-worker-2",
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 4096,
                        "unit": "bytes",
                        "measurement_kind": "observed",
                        "semantics": "citus_fetch_batch_materialized_bytes",
                        "source": "target_intermediate_file_stat",
                    },
                },
            },
            {"id": "replica:1", "kind": "materialized_replica", "attributes": {}},
            {"id": "replica:2", "kind": "materialized_replica", "attributes": {}},
        ]
        edges = [
            {
                "id": f"member:{index}",
                "source": f"attempt:{index}",
                "target": "batch:1",
                "relation": "member_of_transfer_batch",
                "attributes": {},
            }
            for index in (1, 2)
        ]
        edges.extend(
            edge("batch:1", f"replica:{index}", "delivers_replica")
            for index in (1, 2)
        )
        document = {
            "operator_execution_graph": {"nodes": [], "edges": []},
            "runtime_placement_graph": {"nodes": [], "edges": []},
            "intermediate_result_graph": {"nodes": nodes, "edges": edges},
            "canonical_trace": {
                "plan_scope_index": {"operator_identities": []},
                "relation_evidence": [
                    {
                        "relation_ref": f"intermediate_result_graph.edges.{item['id']}",
                        "edge_id": item["id"],
                        "relation": item["relation"],
                    }
                    for item in edges
                ],
            },
        }

        ledger = build_typed_boundary_ledger(document)

        self.assertEqual(len(ledger["records"]), 1)
        record = ledger["records"][0]
        self.assertEqual(record["fragment_binding_count"], 2)
        self.assertEqual(record["dimensions"]["bytes"]["value"], 4096)
        self.assertEqual(
            record["dimensions"]["bytes"]["payload_semantics"],
            "citus_fetch_batch_materialized_bytes",
        )
        self.assertEqual(
            record["dimensions"]["bytes"]["source"],
            "target_intermediate_file_stat",
        )
        self.assertEqual(
            record["artifact_lineage"]["materialized_replica_ids"],
            ["replica:1", "replica:2"],
        )
        self.assertTrue(
            all(not binding["materialized_replica_ids"] for binding in record["bindings"])
        )
        self.assertEqual(
            ledger["rollups"]["worker_to_worker_repartition"]["dimensions"][
                "bytes"
            ]["value"],
            4096,
        )

    def test_repartition_batch_retains_sixteen_bindings_and_one_byte_total(
        self,
    ) -> None:
        nodes = [
            {
                "id": "batch:16",
                "kind": "transfer_batch",
                "attributes": {
                    "region": "eu",
                    "fetch_call_id": "fetch:16",
                    "target_node_id": "eu-worker-2",
                    "transfer_batch_result_count": 16,
                    "result_ids": [f"result:{index}" for index in range(16)],
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 65536,
                        "unit": "bytes",
                        "measurement_kind": "observed",
                        "semantics": "citus_fetch_batch_materialized_bytes",
                    },
                },
            },
            {
                "id": "tuplestore:16",
                "kind": "consumer_tuplestore",
                "attributes": {"region": "eu"},
            },
            {
                "id": "read:16",
                "kind": "consumer_read",
                "attributes": {"region": "eu"},
            },
        ]
        edges = []
        for index in range(16):
            nodes.extend(
                [
                    {
                        "id": f"fragment:{index}",
                        "kind": "produced_fragment",
                        "attributes": {
                            "result_id": f"result:{index}",
                            "source_node_id": "eu-worker-1",
                            "target_node_id": "eu-worker-2",
                            "rows": {"availability": "observed", "value": 10},
                            "bytes": {"availability": "observed", "value": 100},
                        },
                    },
                    {
                        "id": f"attempt:{index}",
                        "kind": "transfer_attempt",
                        "attributes": {
                            "result_id": f"result:{index}",
                            "source_node_id": "eu-worker-1",
                            "target_node_id": "eu-worker-2",
                        },
                    },
                    {
                        "id": f"replica:{index}",
                        "kind": "materialized_replica",
                        "attributes": {"result_id": f"result:{index}"},
                    },
                ]
            )
            edges.extend(
                [
                    edge(f"fragment:{index}", f"attempt:{index}", "transferred_by"),
                    edge(f"attempt:{index}", "batch:16", "member_of_transfer_batch"),
                    edge(f"attempt:{index}", f"replica:{index}", "materializes"),
                    edge("batch:16", f"replica:{index}", "delivers_replica"),
                    edge(f"replica:{index}", "tuplestore:16", "loaded_into_tuplestore"),
                ]
            )
        edges.append(edge("tuplestore:16", "read:16", "emits_function_scan_tuples"))
        graph = {"nodes": nodes, "edges": edges}
        relation_evidence = [
            {
                "relation_ref": f"intermediate_result_graph.edges.{item['id']}",
                "edge_id": item["id"],
                "relation": item["relation"],
            }
            for item in edges
        ]
        document = {
            "operator_execution_graph": {"nodes": [], "edges": []},
            "runtime_placement_graph": {"nodes": [], "edges": []},
            "intermediate_result_graph": graph,
            "canonical_trace": {
                "plan_scope_index": {"operator_identities": []},
                "relation_evidence": relation_evidence,
            },
        }

        ledger = build_typed_boundary_ledger(document)

        self.assertEqual(len(ledger["records"]), 1)
        record = ledger["records"][0]
        self.assertEqual(record["counts"]["fetch_call_count"], 1)
        self.assertEqual(record["counts"]["transfer_batch_count"], 1)
        self.assertEqual(record["counts"]["fragment_binding_count"], 16)
        self.assertEqual(record["counts"]["unique_fragment_count"], 16)
        self.assertEqual(record["dimensions"]["rows"]["value"], 160)
        self.assertEqual(record["dimensions"]["bytes"]["value"], 65536)
        self.assertEqual(record["binding_coverage"]["status"], "complete")
        self.assertEqual(len(record["bindings"]), 16)
        self.assertTrue(
            all(binding["transfer_bytes"]["value"] is None for binding in record["bindings"])
        )
        self.assertTrue(
            all(
                binding["transfer_bytes"]["reason_code"]
                == "bytes_observed_only_for_transfer_batch"
                for binding in record["bindings"]
            )
        )
        rollup = ledger["rollups"]["worker_to_worker_repartition"]
        self.assertEqual(rollup["counts"]["fragment_binding_count"], 16)
        self.assertEqual(rollup["counts"]["transfer_batch_count"], 1)
        self.assertEqual(rollup["dimensions"]["bytes"]["value"], 65536)
        self.assertEqual(rollup["source_target_pairs"][0]["source"], "eu-worker-1")
        self.assertEqual(rollup["source_target_pairs"][0]["target"], "eu-worker-2")

    def test_coordinator_target_repartition_is_a_separate_typed_cut(self) -> None:
        nodes = [
            {
                "id": "fragment:1",
                "kind": "produced_fragment",
                "attributes": {
                    "result_id": "result:1",
                    "source_node_id": "eu-worker-1",
                    "target_node_id": "eu-coord-1",
                    "rows": {"availability": "observed", "value": 12},
                },
            },
            {
                "id": "attempt:1",
                "kind": "transfer_attempt",
                "attributes": {
                    "result_id": "result:1",
                    "produced_fragment_id": "fragment:1",
                    "target_node_id": "eu-coord-1",
                },
            },
            {
                "id": "batch:1",
                "kind": "transfer_batch",
                "attributes": {
                    "region": "eu",
                    "fetch_call_id": "fetch:1",
                    "target_node_id": "eu-coord-1",
                    "target_node_role": "coordinator",
                    "transfer_bytes": {
                        "availability": "observed",
                        "value": 2048,
                        "unit": "bytes",
                        "measurement_kind": "observed",
                    },
                },
            },
        ]
        edges = [
            edge("fragment:1", "attempt:1", "transferred_by"),
            edge("attempt:1", "batch:1", "member_of_transfer_batch"),
        ]
        document = {
            "operator_execution_graph": {"nodes": [], "edges": []},
            "runtime_placement_graph": {"nodes": [], "edges": []},
            "intermediate_result_graph": {"nodes": nodes, "edges": edges},
            "canonical_trace": {
                "plan_scope_index": {"operator_identities": []},
                "relation_evidence": [
                    {
                        "relation_ref": f"intermediate_result_graph.edges.{item['id']}",
                        "edge_id": item["id"],
                        "relation": item["relation"],
                    }
                    for item in edges
                ],
            },
        }

        ledger = build_typed_boundary_ledger(document)

        record = ledger["records"][0]
        self.assertEqual(record["boundary_kind"], "worker_to_region_repartition")
        self.assertEqual(record["source"]["worker_ids"], ["eu-worker-1"])
        self.assertEqual(record["target"]["role"], "regional_coordinator")
        self.assertEqual(record["dimensions"]["bytes"]["value"], 2048)
        self.assertNotIn("worker_to_worker_repartition", ledger["rollups"])
        self.assertEqual(
            ledger["rollups"]["worker_to_region_repartition"]["record_count"], 1
        )

    def test_missing_worker_fetch_bytes_are_reported_as_missing_coverage(self) -> None:
        nodes = [
            {
                "id": "attempt:1",
                "kind": "transfer_attempt",
                "attributes": {
                    "result_id": "result:1",
                    "source_node_id": "eu-worker-1",
                    "target_node_id": "eu-worker-2",
                },
            },
            {
                "id": "batch:1",
                "kind": "transfer_batch",
                "attributes": {
                    "region": "eu",
                    "fetch_call_id": "fetch:1",
                    "target_node_id": "eu-worker-2",
                    "target_node_role": "worker",
                    "transfer_bytes": {
                        "availability": "missing",
                        "reason_code": "fetch_batch_bytes_not_captured",
                        "unit": "bytes",
                        "measurement_kind": "observed",
                        "semantics": "citus_fetch_batch_materialized_bytes",
                    },
                },
            },
        ]
        edges = [edge("attempt:1", "batch:1", "member_of_transfer_batch")]
        document = {
            "operator_execution_graph": {"nodes": [], "edges": []},
            "runtime_placement_graph": {"nodes": [], "edges": []},
            "intermediate_result_graph": {"nodes": nodes, "edges": edges},
            "canonical_trace": {
                "plan_scope_index": {"operator_identities": []},
                "relation_evidence": [
                    {
                        "relation_ref": (
                            f"intermediate_result_graph.edges.{edges[0]['id']}"
                        ),
                        "edge_id": edges[0]["id"],
                        "relation": "member_of_transfer_batch",
                    }
                ],
            },
        }

        ledger = build_typed_boundary_ledger(document)
        measurement = ledger["rollups"]["worker_to_worker_repartition"][
            "dimensions"
        ]["bytes"]

        self.assertEqual(measurement["availability"], "missing")
        self.assertEqual(measurement["coverage_status"], "missing")
        self.assertEqual(
            measurement["reason_code"],
            "fetch_batch_bytes_not_captured",
        )

    def test_same_region_statements_remain_separate_coordinator_accounts(self) -> None:
        bundle = trace_bundle()
        second_sql = (
            "SELECT tenant_id, count(*) FROM public.events_archive "
            "GROUP BY tenant_id"
        )
        second_scan = deepcopy(bundle["gac_plan"]["Plan"]["Plans"][0])
        second_scan["Relation Name"] = "events_archive"
        second_scan["Remote SQL"] = second_sql
        second_scan["Actual Rows"] = 7
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        second_regional = deepcopy(bundle["regional_plans"][0])
        second_regional["source_remote_sql"] = second_sql
        second_regional["global_pid"] = "1002"
        second_regional["coordinator_pid"] = "5002"
        second_regional["plan"]["Plan"]["Actual Rows"] = 7
        second_regional["plan"]["Plan"]["Distributed Query"]["Job"] = {
            "Task Count": 0,
            "Tasks": [],
        }
        bundle["regional_plans"].append(second_regional)

        coordinators = build_execution_account(build_trace_document(bundle))["ledgers"][
            "coordinators"
        ]

        self.assertEqual(len(coordinators["regional"]), 2)
        self.assertEqual(coordinators["by_region"]["eu"]["statement_count"], 2)
        self.assertEqual(
            coordinators["by_region"]["eu"]["outgoing_gac_boundaries"][
                "record_count"
            ],
            2,
        )

    def test_account_uses_current_catalog_semantics_for_observed_fdw_bytes(self) -> None:
        document = build_trace_document(trace_bundle())
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "region_to_gac_payload_bytes"
        )
        metric["value"] = 4096
        metric["availability"] = "observed"
        metric["coverage"] = {"status": "complete"}
        metric["measurement_kind"] = "derived"

        account = build_execution_account(document)

        self.assertEqual(
            account["ledgers"]["dataflow"]["values"][
                "region_to_gac_payload_bytes"
            ]["measurement_kind"],
            "observed",
        )

    def test_account_does_not_convert_missing_values_to_zero(self) -> None:
        account = build_execution_account(build_trace_document(trace_bundle()))

        self.assertNotIn(
            "repartition_transfer_bytes",
            account["ledgers"]["dataflow"]["values"],
        )
        self.assertFalse(account["quality"]["missing_is_zero"])

    def test_observed_concurrent_regional_layer_is_not_structural_morphology(
        self,
    ) -> None:
        document = build_trace_document(trace_bundle())
        document["temporal_execution_view"]["parallelism_layers"][
            "gac_to_regions"
        ]["status"] = "observed_concurrent"

        account = build_execution_account(document)

        self.assertNotIn(
            "asynchronous_regional_branches",
            account["morphology"]["mechanisms"],
        )

    def test_spill_is_materialization_evidence_not_structural_morphology(
        self,
    ) -> None:
        document = build_trace_document(trace_bundle())
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "spill_operator_count"
        )
        metric["value"] = 3
        metric["availability"] = "observed"
        metric["coverage"] = {"status": "complete"}

        account = build_execution_account(document)

        self.assertEqual(
            account["ledgers"]["materialization"]["values"][
                "spill_operator_count"
            ]["value"],
            3,
        )
        self.assertNotIn(
            "temporary_materialization",
            account["morphology"]["mechanisms"],
        )

    def test_account_omits_numeric_zero_with_unavailable_coverage(self) -> None:
        document = build_trace_document(trace_bundle())
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "remote_transfer_count"
        )
        metric["value"] = 0
        metric["availability"] = "observed"
        metric["coverage"] = {"status": "unavailable", "observed": 0}

        account = build_execution_account(document)

        self.assertNotIn(
            "remote_transfer_count",
            account["ledgers"]["structure"]["values"],
        )
        self.assertIn(
            "remote_transfer_count",
            account["quality"]["metric_coverage"]["unavailable_metric_ids"],
        )

    def test_account_retains_partial_metric_with_coverage_status(self) -> None:
        document = build_trace_document(trace_bundle())
        metric = next(
            item
            for item in document["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "worker_to_region_task_payload_bytes"
        )
        metric["coverage"] = {"status": "partial"}

        account = build_execution_account(document)
        value = account["ledgers"]["dataflow"]["values"][
            "worker_to_region_task_payload_bytes"
        ]

        self.assertEqual(value["coverage_status"], "partial")
        self.assertIn(
            "worker_to_region_task_payload_bytes",
            account["quality"]["metric_coverage"]["partial_metric_ids"],
        )

    def test_account_exposes_scoped_worker_distributions(self) -> None:
        account = build_execution_account(
            build_trace_document(trace_bundle(task_rows=(0, 400)))
        )
        distribution = account["ledgers"]["distribution"]

        self.assertTrue(distribution["workload_scopes"])
        scope_rollups = distribution["scope_rollups"]
        worker_rollup = scope_rollups["workers"]
        self.assertEqual(
            worker_rollup["dimensions"]["input_rows"]["values"]["cv"]["value"],
            1,
        )
        self.assertEqual(
            worker_rollup["dimensions"]["input_rows"]["hottest_entity_id"],
            "worker:eu:eu-worker-2",
        )
        concentrated_worker = worker_rollup["entities"]["worker:eu:eu-worker-2"]
        input_rows = concentrated_worker["dimensions"]["input_rows"]
        self.assertEqual(input_rows["value"], 400.0)
        self.assertEqual(input_rows["unit"], "rows")
        self.assertEqual(input_rows["measurement_kind"], "derived")
        self.assertEqual(
            input_rows["metric_definition_id"],
            "distribution.entity.input_rows.v1",
        )
        self.assertEqual(
            concentrated_worker["identity"],
            {"region": "eu", "worker_host": "eu-worker-2"},
        )
        self.assertEqual(
            set(scope_rollups),
            {"regions", "workers", "stages", "relations", "shards", "semantics"},
        )
        self.assertEqual(scope_rollups["stages"]["entity_count"], 1)
        self.assertEqual(scope_rollups["relations"]["entity_count"], 1)
        shard = scope_rollups["shards"]["entities"]["shard:eu:events_103"]
        self.assertEqual(
            shard["identity"],
            {
                "region": "eu",
                "relation": "events",
                "physical_relation": "events_103",
                "shard_id": "103",
                "task_shard_id": "103",
                "shard_identity_kind": "task_and_physical_relation",
                "worker_hosts": ["eu-worker-2"],
            },
        )

    def test_distribution_comparisons_do_not_mix_regional_worker_fleets(self) -> None:
        rollups = {
            "regions": {
                "entities": [
                    {"entity_id": "region:eu", "region": "eu", "input_rows": 300},
                    {"entity_id": "region:us", "region": "us", "input_rows": 700},
                ]
            },
            "workers": {
                "entities": [
                    {"entity_id": "worker:eu:1", "region": "eu", "worker_host": "eu-1", "input_rows": 100},
                    {"entity_id": "worker:eu:2", "region": "eu", "worker_host": "eu-2", "input_rows": 200},
                    {"entity_id": "worker:us:1", "region": "us", "worker_host": "us-1", "input_rows": 300},
                    {"entity_id": "worker:us:2", "region": "us", "worker_host": "us-2", "input_rows": 400},
                ]
            },
            "shards": {"entities": []},
        }

        groups = {
            item["comparison_id"]: item
            for item in account_comparison_groups(rollups)
        }

        self.assertEqual(set(groups), {"regions", "workers:eu", "workers:us"})
        self.assertEqual(groups["workers:eu"]["entity_count"], 2)
        self.assertEqual(
            groups["workers:eu"]["dimensions"]["input_rows"]["values"]["p50"]["value"],
            150,
        )
        self.assertEqual(
            groups["workers:us"]["dimensions"]["input_rows"]["values"]["p50"]["value"],
            350,
        )

    def test_account_exposes_each_relation_in_a_multi_relation_worker_plan(self) -> None:
        bundle = trace_bundle(task_rows=(100, 300))
        bundle["worker_actual_plans"][0]["plan"]["Plan"]["Plans"].append(
            {
                "Node Type": "Seq Scan",
                "Relation Name": "users_202",
                "Actual Rows": 40,
                "Actual Loops": 1,
                "Actual Total Time": 2,
                "Temp Written Blocks": 0,
            }
        )

        account = build_execution_account(build_trace_document(bundle))
        rollups = account["ledgers"]["distribution"]["scope_rollups"]

        events = rollups["relations"]["entities"]["relation:eu:events"]
        users = rollups["relations"]["entities"]["relation:eu:users"]
        self.assertEqual(events["dimensions"]["input_rows"]["value"], 400)
        self.assertEqual(users["dimensions"]["input_rows"]["value"], 40)
        self.assertNotIn("output_rows", users["dimensions"])
        self.assertNotIn("duration_ms", users["dimensions"])
        self.assertEqual(rollups["shards"]["entity_count"], 3)


def edge(source: str, target: str, relation: str) -> dict[str, object]:
    return {
        "id": f"edge:{relation}:{source}:{target}",
        "source": source,
        "target": target,
        "relation": relation,
        "attributes": {},
    }


if __name__ == "__main__":
    unittest.main()
