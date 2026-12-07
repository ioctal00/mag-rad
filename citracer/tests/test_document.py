from __future__ import annotations

import hashlib
import json
import unittest
from copy import deepcopy

from citracer.trace.document import (
    build_trace_document,
    prepare_trace_document,
    validate_trace_document,
)
from citracer.reconstruction.canonical_trace import build_plan_scope_index
from citracer.core.evidence import OutputPolicy
from citracer.core.model import TraceContractError
from citracer.reconstruction.plans import correlation_sql_hash
from citracer.output.text import render_text
from tests.fixtures import plan, trace_bundle


class TraceDocumentTest(unittest.TestCase):
    def test_accepts_postgres_fdw_backend_with_bounded_capture_membership(self) -> None:
        bundle = trace_bundle()
        bundle["capture_membership_token"] = "capture-window-a"
        regional = bundle["regional_plans"][0]
        regional["application_name"] = "postgres_fdw"
        regional["capture_trace_id"] = ""
        regional["capture_window_id"] = "capture-window-a"

        document = build_trace_document(bundle)

        self.assertTrue(document["validation"]["valid"])
        execution = next(
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "regional_execution"
        )
        self.assertEqual(execution["attributes"]["application_name"], "postgres_fdw")
        self.assertEqual(
            execution["attributes"]["capture_window_id"], "capture-window-a"
        )

    def test_accepts_citus_internal_application_name_with_exact_capture_trace_id(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["application_name"] = "citus_run_command gpid=10000001234"
        regional["capture_trace_id"] = bundle["trace_token"]

        document = build_trace_document(bundle)

        self.assertTrue(document["validation"]["valid"])
        execution = next(
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "regional_execution"
        )
        self.assertEqual(
            execution["attributes"]["application_name"],
            "citus_run_command gpid=10000001234",
        )
        self.assertEqual(
            execution["attributes"]["capture_trace_id"], bundle["trace_token"]
        )

    def test_builds_complete_deterministic_document(self) -> None:
        first = build_trace_document(trace_bundle())
        second = build_trace_document(trace_bundle())

        self.assertEqual(first, second)
        self.assertTrue(first["validation"]["complete"])
        self.assertFalse(
            first["capture_context"]["instrumentation"]["operator_timing_requested"]
        )
        trace_node = next(
            node
            for node in first["operator_execution_graph"]["nodes"]
            if node["kind"] == "trace"
        )
        self.assertEqual(trace_node["attributes"]["duration_ms"], 25.0)
        self.assertEqual(
            trace_node["attributes"]["timing_source"],
            "gac_clock_timestamp_markers",
        )
        self.assertEqual(
            first["operator_execution_graph"]["coverage"]["actual_worker_plans"]["matched_tasks"],
            2,
        )
        self.assertIn("execution_state", first)
        self.assertIn("canonical_snapshot", first)
        self.assertIn("canonical_trace", first)
        self.assertIn("evidence_ledger", first)
        self.assertEqual(
            first["execution_account"]["schema"], "citracer-execution-account"
        )
        self.assertIn("distributed_stage_view", first)
        self.assertEqual(first["distributed_stage_view"]["stage_count"], 0)
        canonical_trace = first["canonical_trace"]
        self.assertEqual(
            canonical_trace["schema_version"], "citracer-canonical-trace-v1"
        )

        self.assertFalse(canonical_trace["issues"])
        self.assertEqual(
            canonical_trace["components"]["artifact_lineage_graph"]["ref"],
            "intermediate_result_graph",
        )
        self.assertFalse(
            canonical_trace["capability_manifest"]["citus_patch_enabled"]
        )
        snapshot = first["canonical_snapshot"]
        self.assertEqual(
            snapshot["component_map"],
            {
                "I": "identity",
                "G": "graph",
                "E": "evidence",
                "T": "time",
                "M": "metrics",
                "C": "context",
                "R": "results",
                "P": "quality",
            },
        )
        self.assertTrue(snapshot["metrics"]["values"])
        self.assertTrue(
            all(
                item["evidence_kind"] in {"observed", "derived", "proxy", "ambient"}
                and item["measurement_kind"]
                in {"observed", "derived", "proxy", "declared"}
                and item["attribution"]
                in {
                    "query_direct",
                    "query_associated",
                    "sampled_query_activity",
                    "execution_context",
                    "ambient_node_context",
                }
                and item["availability"]
                in {
                    "observed",
                    "not_applicable",
                    "unsupported",
                    "missing",
                    "ambiguous",
                    "invalid",
                }
                and item["entity_id"].startswith("trace:")
                and item["time_window"]["timeline_ref"]
                == "temporal_execution_view"
                and item["source"]
                and item["uncertainty"]["status"] == "not_quantified"
                for item in snapshot["metrics"]["values"]
            )
        )
        self.assertIn("temporal_execution_view", first)
        self.assertEqual(
            first["execution_state"]["outcomes"]["gac_plan_runtime_ms"], 25.0
        )
        self.assertEqual(
            first["execution_state"]["temporal_execution_view_ref"],
            "temporal_execution_view",
        )
        self.assertEqual(
            first["execution_state"]["distributed_stage_view_ref"],
            "distributed_stage_view",
        )
        self.assertNotIn("logical_graph", first)
        self.assertNotIn("physical_graph", first)

    def test_local_gac_plan_does_not_require_distributed_layers(self) -> None:
        bundle = trace_bundle()
        bundle["gac_plan"] = plan(
            "Aggregate",
            **{
                "Actual Rows": 1,
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "local_rollup",
                        "Actual Rows": 10,
                    }
                ],
            },
        )
        bundle["regional_plans"] = []
        bundle["worker_actual_plans"] = []

        document = build_trace_document(bundle)
        coverage = document["operator_execution_graph"]["coverage"]

        self.assertTrue(document["validation"]["complete"])
        self.assertEqual(document["evidence_coverage"]["plans"]["status"], "complete")
        self.assertEqual(coverage["fdw_dispatch"]["status"], "not_applicable")
        self.assertEqual(coverage["regional_plan"]["status"], "not_applicable")
        self.assertEqual(coverage["actual_worker_plans"]["status"], "not_applicable")

    def test_plan_scope_index_rejects_cross_statement_plan_child(self) -> None:
        graph = {
            "trace_token": "trace-1",
            "nodes": [
                {"id": "trace", "kind": "trace", "attributes": {}},
                {"id": "worker-a", "kind": "worker_execution", "attributes": {"worker_pid": "10"}},
                {"id": "worker-b", "kind": "worker_execution", "attributes": {"worker_pid": "11"}},
                {"id": "operator-a", "kind": "worker_operator", "attributes": {}},
                {"id": "operator-b", "kind": "worker_operator", "attributes": {}},
            ],
            "edges": [
                {
                    "id": "owner-a",
                    "source": "worker-a",
                    "target": "operator-a",
                    "relation": "actual_worker_plan",
                },
                {
                    "id": "owner-b",
                    "source": "worker-b",
                    "target": "operator-b",
                    "relation": "actual_worker_plan",
                },
                {
                    "id": "bad-child",
                    "source": "operator-a",
                    "target": "operator-b",
                    "relation": "plan_child",
                },
            ],
        }

        index = build_plan_scope_index(graph)

        codes = {issue["code"] for issue in index["issues"]}
        self.assertIn("plan_child_crosses_execution_scope", codes)

    def test_data_flow_bytes_are_observed_only_at_supported_boundaries(self) -> None:
        document = build_trace_document(trace_bundle())
        graph = document["operator_execution_graph"]

        plan_edge = next(
            edge for edge in graph["edges"] if edge["relation"] == "plan_child"
        )
        assert plan_edge["attributes"]["data_flow"]["bytes"] == {
            "availability": "unsupported",
            "value": None,
            "unit": "bytes",
            "reason_code": "postgres_executor_has_no_operator_edge_byte_counter",
            "measurement_kind": "observed",
            "source": "postgresql_executor",
        }

        fdw_edge = next(
            edge for edge in graph["edges"] if edge["relation"] == "fdw_dispatch"
        )
        assert (
            fdw_edge["attributes"]["data_flow"]["bytes"]["reason_code"]
            == "fdw_branch_network_observation_not_available"
        )

        task = next(node for node in graph["nodes"] if node["kind"] == "citus_task")
        payload = task["attributes"]["result_payload_bytes"]
        assert payload["availability"] == "observed"
        assert payload["value"] == 800
        assert payload["boundary"] == "worker_to_regional_coordinator"
        assert payload["measurement_kind"] == "observed"

    def test_labels_regional_finalization_and_repartition_materialization(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["plan"]["Plan"]["Distributed Query"]["Subplans"] = [
            {
                "Intermediate Data Size": "80 MB",
                "Result destination": "Write locally",
            }
        ]
        regional["citus_internal_stage_plans"] = [
            {
                "capture_role": "citus_stage_plan",
                "nesting_level": 1,
                "duration_ms": 17.5,
                "plan": {
                    "Plan": {
                        "Node Type": "Custom Scan",
                        "Custom Plan Provider": "Citus Adaptive",
                        "Actual Rows": 1_000_000,
                        "Actual Total Time": 16.0,
                        "Distributed Query": {
                            "Job": {
                                "Task Count": 12,
                                "Dependent Jobs": [
                                    {"Map Task Count": 64, "Merge Task Count": 12}
                                ],
                            }
                        },
                    }
                },
            }
        ]

        document = build_trace_document(bundle)
        operators = [
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "regional_operator"
            and node["attributes"]["plan_path"] == []
        ]
        by_role = {
            node["attributes"]["citus_stage_role"]: node["attributes"]
            for node in operators
        }

        self.assertEqual(by_role["regional_finalization"]["region"], "eu")
        self.assertEqual(
            by_role["repartition_materialization"]["intermediate_data_size"],
            "80 MB",
        )
        self.assertEqual(
            by_role["repartition_materialization"]["result_destination"],
            "Write locally",
        )
        self.assertEqual(
            by_role["repartition_materialization"]["citus_stage_ordinal"], 0
        )
        locality = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "repartition_locality"
        )
        signals = {item["metric_id"]: item for item in locality["signals"]}
        self.assertEqual(
            signals["intermediate_materialized_bytes"]["value"],
            80 * 1024**2,
        )
        self.assertAlmostEqual(
            signals["intermediate_materialized_bytes_per_source_row"]["value"],
            (80 * 1024**2) / 201,
        )
        self.assertEqual(
            signals["intermediate_materialized_bytes_per_source_row"]["inputs"][
                "source_rows"
            ],
            200.0,
        )
        self.assertEqual(
            signals["repartition_transfer_bytes"]["availability"],
            "missing",
        )

    def test_repartition_worker_evidence_is_owned_by_internal_stage(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["global_pid_correlation_method"] = (
            "sampled_citus_stat_activity"
        )
        regional["plan"]["Plan"]["Distributed Query"]["Subplans"] = [
            {"Intermediate Data Size": "80 MB", "Result destination": "Write locally"}
        ]
        regional["citus_internal_stage_plans"] = [
            {
                "plan": {
                    "Plan": {
                        "Node Type": "Custom Scan",
                        "Custom Plan Provider": "Citus Adaptive",
                        "Distributed Query": {
                            "Job": {
                                "Dependent Jobs": [
                                    {"Map Task Count": 64, "Merge Task Count": 12}
                                ]
                            }
                        },
                    }
                }
            }
        ]
        for worker in bundle["worker_actual_plans"]:
            worker["query_text"] = (
                "SELECT * FROM read_intermediate_results('{stage_1}'::text[], 'binary')"
            )

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        nodes = {node["id"]: node for node in graph["nodes"]}
        links = [
            edge
            for edge in graph["edges"]
            if edge["relation"] == "repartition_stage_worker_execution"
        ]

        self.assertEqual(len(links), 2)
        self.assertTrue(
            all(nodes[edge["source"]]["kind"] == "regional_operator" for edge in links)
        )
        self.assertTrue(
            all(
                nodes[edge["source"]]["attributes"]["citus_stage_role"]
                == "repartition_materialization"
                for edge in links
            )
        )
        self.assertTrue(
            all(edge["attributes"]["stage_binding"] == "single_internal_stage" for edge in links)
        )
        repartition_placements = [
            edge
            for edge in document["runtime_placement_graph"]["edges"]
            if edge["relation"] == "citus_repartition_stage"
        ]
        self.assertEqual(len(repartition_placements), 2)
        stage_view = document["distributed_stage_view"]
        self.assertEqual(stage_view["stage_count"], 1)
        self.assertEqual(len(stage_view["execution_annotations"]), 2)

    def test_hidden_repartition_task_ids_stay_partial_with_observed_stage_plans(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        stage = {"Plan": {"Node Type": "Custom Scan", "Distributed Query": {"Job": {
            "Task Count": 2,
            "Tasks Shown": "None, not supported for re-partition queries",
            "Dependent Jobs": [{"Map Task Count": 4, "Merge Task Count": 2}],
        }}}}
        regional["plan"]["Plan"]["Distributed Query"]["Subplans"] = [{"PlannedStmt": [stage]}]
        regional["citus_internal_stage_plans"] = [{"plan": stage}]
        for worker in bundle["worker_actual_plans"]:
            worker["query_text"] = "SELECT * FROM read_intermediate_results('{stage_1}'::text[], 'binary')"

        document = build_trace_document(bundle)
        coverage = document["operator_execution_graph"]["coverage"]
        self.assertEqual(coverage["citus_tasks"]["unlisted_repartition_tasks"], 2)
        workers = coverage["actual_worker_plans"]
        self.assertEqual(workers["repartition_stage_worker_plans"], 2)
        self.assertEqual(workers["matched_tasks"], 0)
        self.assertEqual(workers["reason_code"], "citus_repartition_task_list_not_exposed")
        self.assertEqual(document["evidence_coverage"]["identity"]["status"], "partial")
        self.assertIn("actual_worker_plans", document["validation"]["incomplete_layers"])

    def test_repeated_citus_stage_hook_event_is_counted_once(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["global_pid_correlation_method"] = (
            "unique_substantive_repartition_worker_lineage"
        )
        regional["plan"]["Plan"]["Distributed Query"]["Subplans"] = [
            {"Intermediate Data Size": "80 MB", "Result destination": "Write locally"}
        ]
        stage_event = {
            "capture_role": "citus_stage_plan",
            "nesting_level": 1,
            "query_id": "880011",
            "plan": {
                "Plan": {
                    "Node Type": "Custom Scan",
                    "Custom Plan Provider": "Citus Adaptive",
                    "Actual Rows": 1_000_000,
                    "Actual Total Time": 16.0,
                    "Distributed Query": {
                        "Job": {
                            "Task Count": 12,
                            "Dependent Jobs": [
                                {"Map Task Count": 64, "Merge Task Count": 12}
                            ],
                        }
                    },
                }
            },
        }
        repeated_event = deepcopy(stage_event)
        repeated_event["started_at_unix"] = 100.0
        repeated_event["finished_at_unix"] = 116.0
        regional["citus_internal_stage_plans"] = [stage_event, repeated_event]
        for worker in bundle["worker_actual_plans"]:
            worker["query_text"] = (
                "SELECT * FROM read_intermediate_results("
                "'{repartition_10_1_0}'::text[], 'binary')"
            )

        document = build_trace_document(bundle)
        stage_view = document["distributed_stage_view"]
        locality = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "repartition_locality"
        )
        signals = {item["metric_id"]: item for item in locality["signals"]}

        self.assertEqual(stage_view["stage_count"], 1)
        self.assertEqual(stage_view["stages"][0]["stage_observation_count"], 2)
        self.assertEqual(
            stage_view["stages"][0]["deduplicated_observation_count"], 1
        )
        self.assertEqual(
            signals["repartition_map_task_count_sum"]["value"], 64.0
        )
        self.assertEqual(
            signals["repartition_map_task_count_sum"]["inputs"],
            {
                "aggregation_unit": "unique_canonical_citus_stage",
                "observed_stage_plan_count": 2,
                "unique_stage_count": 1,
                "deduplicated_stage_observation_count": 1,
            },
        )
        self.assertEqual(
            signals["repartition_merge_task_count_sum"]["value"], 12.0
        )
        self.assertEqual(
            signals["repartition_final_task_count_sum"]["value"], 12.0
        )
        duplicate_issues = [
            issue
            for issue in document["operator_execution_graph"]["issues"]
            if issue["code"] == "duplicate_citus_stage_observation"
        ]
        self.assertEqual(len(duplicate_issues), 1)

    def test_worker_task_matching_does_not_require_retained_sql_text(self) -> None:
        bundle = trace_bundle()
        for record in bundle["worker_actual_plans"]:
            query_text = record.pop("query_text")
            record["source_text_sha256"] = hashlib.sha256(
                query_text.encode("utf-8")
            ).hexdigest()
            record["capture_role"] = "task_plan"
            record["plan"].pop("Query Text", None)

        document = build_trace_document(bundle)

        self.assertTrue(document["validation"]["complete"])
        workers = [
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "worker_execution"
        ]
        self.assertTrue(all(not node["attributes"]["query_text"] for node in workers))
        self.assertTrue(
            all(node["attributes"]["source_text_sha256"] for node in workers)
        )

    def test_worker_task_correlation_ignores_one_transport_semicolon(self) -> None:
        bundle = trace_bundle()
        for record in bundle["worker_actual_plans"]:
            query_text = record.pop("query_text")
            record["source_text_sha256"] = hashlib.sha256(
                (query_text + ";").encode("utf-8")
            ).hexdigest()
            record["correlation_text_sha256"] = correlation_sql_hash(
                query_text + ";"
            )
            record["capture_role"] = "task_plan"
            record["plan"].pop("Query Text", None)

        document = build_trace_document(bundle)

        self.assertTrue(document["validation"]["complete"])
        self.assertEqual(
            document["operator_execution_graph"]["coverage"]
            ["actual_worker_plans"]["matched_tasks"],
            2,
        )

    def test_separates_operator_and_runtime_placement_graphs(self) -> None:
        document = build_trace_document(trace_bundle())
        physical = document["runtime_placement_graph"]
        roles = {node["attributes"]["role"] for node in physical["nodes"]}

        self.assertEqual(roles, {"gac", "regional_coordinator", "worker"})
        self.assertTrue(physical["bindings"])
        self.assertFalse(physical["ambient_observations"][0]["query_attributed"])

    def test_preserves_declared_dataset_configuration_and_version_context(self) -> None:
        bundle = trace_bundle()
        bundle["execution_context"] = {
            "query_identity": {
                "normalized_sql_hash": "sql-hash-a",
                "logical_question_id": "tenant-count",
                "query_variant_id": "baseline",
            },
            "dataset": {"snapshot_id": "dataset-n2-fixed"},
            "configuration": {"gac": {"work_mem": "4MB"}},
            "versions": {"postgresql": "18", "citus": "13"},
            "postgres_nodes": {
                "gac-1": {
                    "node_role": "gac",
                    "metadata": {
                        "effective_settings": [
                            {
                                "name": "work_mem",
                                "setting": "4096",
                                "unit": "kB",
                                "source": "default",
                            }
                        ]
                    },
                }
            },
            "hardware": {"gac-1": {"memory_bytes": 4294967296}},
            "catalog": {"relations": {"events": {"reltuples": 1000}}},
        }

        state = build_trace_document(bundle)["execution_state"]

        self.assertEqual(state["query_identity"]["normalized_sql_hash"], "sql-hash-a")
        self.assertEqual(state["context"]["dataset"]["snapshot_id"], "dataset-n2-fixed")
        self.assertEqual(state["context"]["configuration"]["gac"]["work_mem"], "4MB")
        self.assertEqual(state["context"]["versions"]["citus"], "13")
        self.assertEqual(
            state["context"]["postgres_nodes"]["gac-1"]["metadata"]
            ["effective_settings"][0]["source"],
            "default",
        )
        self.assertEqual(state["context"]["hardware"]["gac-1"]["memory_bytes"], 4294967296)
        self.assertEqual(
            state["context"]["catalog"]["relations"]["events"]["reltuples"],
            1000,
        )

    def test_canonical_trace_is_the_only_cross_projection_contract(self) -> None:
        document = build_trace_document(trace_bundle())
        canonical = document["canonical_trace"]

        self.assertNotIn("canonical_graph", document)
        self.assertEqual(
            canonical["components"]["plan_graphs"]["ref"],
            "operator_execution_graph",
        )
        self.assertEqual(
            canonical["components"]["placement_graph"]["ref"],
            "runtime_placement_graph",
        )
        self.assertEqual(
            document["canonical_snapshot"]["graph"]["canonical_trace_ref"],
            "canonical_trace",
        )

    def test_compact_output_checksums_artifacts_without_repeating_payloads(self) -> None:
        document = build_trace_document(
            trace_bundle(), source_bundle_ref="captures/trace-a.json"
        )
        inventory = document["artifact_inventory"]
        artifact_ids = {item["artifact_id"] for item in inventory["artifacts"]}
        linked = {
            node["attributes"].get("evidence_artifact_id")
            for node in document["operator_execution_graph"]["nodes"]
            if node["attributes"].get("evidence_artifact_id")
        }

        self.assertEqual(inventory["artifact_count"], 5)
        self.assertEqual(inventory["artifact_count"], len(artifact_ids))
        self.assertLessEqual(linked, artifact_ids)
        self.assertEqual(inventory["detail_level"], "compact")
        self.assertEqual(inventory["source_bundle_ref"], "captures/trace-a.json")
        self.assertTrue(all("payload" not in item for item in inventory["artifacts"]))
        self.assertTrue(all(len(item["sha256"]) == 64 for item in inventory["artifacts"]))

    def test_full_output_embeds_raw_artifacts_and_all_signal_references(self) -> None:
        compact = build_trace_document(trace_bundle())
        document = build_trace_document(
            trace_bundle(),
            output_policy=OutputPolicy.for_detail_level("full"),
        )
        artifacts = document["artifact_inventory"]["artifacts"]
        signals = [
            signal
            for domain in document["regime_characterization"]["domains"]
            for signal in domain["signals"]
        ]

        self.assertEqual(document["capture_context"]["detail_level"], "full")
        self.assertEqual(document["document_id"], compact["document_id"])
        self.assertEqual(document["canonical_trace"], compact["canonical_trace"])
        self.assertEqual(document["execution_state"], compact["execution_state"])
        self.assertTrue(all(item.get("payload") for item in artifacts))
        self.assertTrue(all(not item["evidence_refs_truncated"] for item in signals))
        self.assertTrue(
            all(item["evidence_ref_count"] == len(item["evidence_refs"]) for item in signals)
        )

    def test_reports_metric_and_timing_availability_without_scalar_score(self) -> None:
        document = build_trace_document(trace_bundle())
        coverage = document["evidence_coverage"]

        self.assertEqual(coverage["identity"]["matched_worker_executions"], 2)
        self.assertEqual(coverage["identity"]["missing_worker_executions"], 0)
        self.assertEqual(coverage["identity"]["status"], "complete")
        self.assertEqual(coverage["plans"]["status"], "complete")
        self.assertEqual(coverage["timing"]["status"], "recorded")
        self.assertEqual(coverage["artifacts"]["status"], "recorded")
        self.assertEqual(coverage["timing"]["critical_path"]["status"], "partial")
        self.assertIsNone(coverage["timing"]["critical_path"]["reason"])
        self.assertTrue(coverage["interpretation"]["no_scalar_score"])
        self.assertNotIn("score", coverage)

    def test_coordinator_owned_task_is_complete_without_worker_plan(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["coordinator_endpoint"] = "10.0.0.10:5432"
        job = regional["plan"]["Plan"]["Distributed Query"]["Job"]
        job["Task Count"] = 1
        job["Tasks"] = [job["Tasks"][0]]
        job["Tasks"][0]["Node"] = "host=10.0.0.10 port=5432 dbname=app"
        bundle["worker_actual_plans"] = []

        document = build_trace_document(bundle)
        coverage = document["evidence_coverage"]
        graph_coverage = document["operator_execution_graph"]["coverage"]

        self.assertEqual(coverage["identity"]["coordinator_local_tasks"], 1)
        self.assertEqual(coverage["identity"]["missing_worker_executions"], 0)
        self.assertEqual(coverage["identity"]["status"], "complete")
        self.assertEqual(graph_coverage["actual_worker_plans"]["status"], "complete")
        self.assertEqual(
            graph_coverage["actual_worker_plans"]["coordinator_local_tasks"], 1
        )

    def test_materializes_tasks_omitted_from_representative_citus_explain(self) -> None:
        bundle = trace_bundle()
        job = bundle["regional_plans"][0]["plan"]["Plan"]["Distributed Query"]["Job"]
        job["Tasks"] = job["Tasks"][:1]
        for worker in bundle["worker_actual_plans"]:
            worker["capture_role"] = "task_plan"
            worker["correlation_text_sha256"] = correlation_sql_hash(
                worker["query_text"]
            )
            worker["query_text"] = ""

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        tasks = [node for node in graph["nodes"] if node["kind"] == "citus_task"]
        runtime_tasks = [
            node
            for node in tasks
            if node["attributes"].get("identity_source")
            == "worker_runtime_observation"
        ]

        self.assertEqual(len(tasks), 2)
        self.assertEqual(len(runtime_tasks), 1)
        self.assertEqual(
            runtime_tasks[0]["attributes"]["physical_relations"],
            ["events_103"],
        )
        self.assertEqual(
            graph["coverage"]["actual_worker_plans"]["expected_tasks"], 2
        )
        self.assertEqual(
            graph["coverage"]["actual_worker_plans"]["matched_tasks"], 2
        )
        self.assertEqual(
            graph["coverage"]["actual_worker_plans"]["status"], "complete"
        )
        self.assertTrue(document["validation"]["complete"])

    def test_reports_drf_and_isf_without_domain_score(self) -> None:
        document = build_trace_document(trace_bundle(task_rows=(180, 20)))
        domains = {
            domain["domain_id"]: domain
            for domain in document["regime_characterization"]["domains"]
        }
        reduction = {item["name"]: item for item in domains["regional_reduction"]["signals"]}
        imbalance = {item["name"]: item for item in domains["imbalance"]["signals"]}
        remote = {item["name"]: item for item in domains["remote_fdw_path"]["signals"]}

        self.assertEqual(reduction["drf_rows"]["value"], 20.0)
        self.assertEqual(
            reduction["drf_rows"]["inputs"],
            {
                "regional_input_rows": 200.0,
                "regional_output_rows": 10.0,
                "semantic_scope": "aggregate",
                "required_semantic_scope": "aggregate",
                "reason": None,
            },
        )
        self.assertEqual(
            document["regime_characterization"]["row_flow_semantics"][
                "semantic_scope"
            ],
            "aggregate",
        )
        self.assertAlmostEqual(imbalance["task_scan_rows_isf_normalized"]["value"], 0.8)
        self.assertEqual(
            imbalance["task_scan_rows_isf_normalized"]["inputs"]["values"],
            [20.0, 180.0],
        )
        self.assertNotIn("score", domains["imbalance"])
        self.assertEqual(
            reduction["worker_to_region_task_payload_bytes"]["value"], 1600.0
        )
        self.assertEqual(
            reduction["worker_to_region_task_payload_bytes"]["inputs"],
            {
                "observed_task_count": 2,
                "expected_task_count": 2,
                "boundary": "worker_to_regional_citus_coordinator",
            },
        )
        self.assertEqual(remote["region_to_gac_rows"]["value"], 10.0)
        self.assertEqual(
            remote["region_to_gac_payload_bytes"]["availability"],
            "missing",
        )
        self.assertAlmostEqual(
            remote["fdw_inclusive_time_sum_over_root"]["value"], 0.8
        )
        self.assertAlmostEqual(
            remote["fdw_longest_branch_time_over_root"]["value"], 0.8
        )
        self.assertEqual(
            remote["fdw_observed_interval_union_over_root"]["availability"],
            "missing",
        )
        self.assertEqual(
            remote["fdw_observed_overlap"]["availability"], "missing"
        )

        tasks = [
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "citus_task"
        ]
        self.assertEqual(
            {tuple(node["attributes"]["inferred_shard_ids"]) for node in tasks},
            {("102",), ("103",)},
        )
        self.assertEqual(
            {tuple(node["attributes"]["physical_relations"]) for node in tasks},
            {("public.events_102",), ("public.events_103",)},
        )

        locality = {
            item["name"]: item
            for item in domains["repartition_locality"]["signals"]
        }
        self.assertEqual(domains["repartition_locality"]["evidence_status"], "partial")
        self.assertEqual(
            domains["repartition_locality"]["coverage"]["hook_capture_status"],
            "unavailable",
        )
        self.assertEqual(locality["repartition_marker_count"]["value"], 0)
        self.assertEqual(
            locality["repartition_marker_count"]["availability"], "observed"
        )
        self.assertIsNone(locality["repartition_stage_count"]["value"])
        self.assertEqual(
            locality["repartition_stage_count"]["availability"],
            "not_applicable",
        )
        self.assertEqual(
            locality["repartition_stage_count"]["reason_code"],
            "no_repartition_stage",
        )

    def test_tcp_info_bytes_are_attributed_to_the_exact_fdw_branch(self) -> None:
        bundle = trace_bundle()
        bundle["gac_plan"]["Plan"]["Plans"][0]["Citracer Branch ID"] = (
            "fdw-branch-1"
        )
        bundle["gac_network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "availability": "observed",
            "byte_semantics": (
                "tcp_application_stream_bytes_including_postgresql_protocol_and_"
                "tls_framing_excluding_ip_tcp_headers"
            ),
            "coverage": {"status": "complete"},
            "total_bytes_received": 1048576,
            "endpoints": [
                {
                    "socket_cookie": 99,
                    "local_address": "10.0.0.1",
                    "local_port": 44000,
                    "remote_address": "10.0.0.10",
                    "remote_port": 5432,
                    "opened_during_query": False,
                    "bytes_received": 1048576,
                    "bytes_acked": 4096,
                }
            ],
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "server_oid": 19001,
                    "cursor_number": 1,
                    "async_capable": False,
                    "fetch_size": 1000,
                    "fetch_batch_count": 2,
                    "rescan_count": 0,
                    "async_handoff_count": 0,
                    "availability": "observed",
                    "reason_code": None,
                    "coverage": {
                        "status": "complete",
                        "sample_error_count": 0,
                        "async_handoff_count": 0,
                    },
                    "socket_cookie": 99,
                    "local_address": "10.0.0.1",
                    "local_port": 44000,
                    "remote_address": "10.0.0.10",
                    "remote_port": 5432,
                    "bytes_received": 1048576,
                }
            ],
            "reconciliation": {
                "branch_bytes_received": 1048576,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        network_nodes = [
            node for node in graph["nodes"]
            if node["kind"] == "fdw_network_observation"
        ]
        dispatch = next(
            node for node in graph["nodes"] if node["kind"] == "fdw_dispatch"
        )
        remote = next(
            domain for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "remote_fdw_path"
        )
        payload = next(
            signal for signal in remote["signals"]
            if signal["name"] == "region_to_gac_payload_bytes"
        )

        self.assertEqual(len(network_nodes), 1)
        self.assertEqual(
            network_nodes[0]["attributes"]["fdw_branch_id"], "fdw-branch-1"
        )
        self.assertEqual(
            network_nodes[0]["attributes"]["fdw_cursor_number"], 1
        )
        self.assertEqual(
            dispatch["attributes"]["region_to_gac_payload_bytes"]["value"],
            1048576,
        )
        self.assertEqual(dispatch["attributes"]["fdw_fetch_size"], 1000)
        self.assertEqual(dispatch["attributes"]["fdw_fetch_batch_count"], 2)
        self.assertEqual(
            dispatch["attributes"]["fdw_fetch_coverage"]["status"], "complete"
        )
        self.assertEqual(payload["value"], 1048576.0)
        self.assertEqual(payload["availability"], "observed")
        self.assertEqual(payload["coverage"]["status"], "complete")

    def test_shared_socket_keeps_separate_fdw_branch_measurements(self) -> None:
        bundle = trace_bundle()
        first_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        first_scan["Citracer Branch ID"] = "fdw-branch-1"
        first_scan["Citracer Cursor Number"] = 1
        second_scan = deepcopy(first_scan)
        second_scan["Citracer Branch ID"] = "fdw-branch-2"
        second_scan["Citracer Cursor Number"] = 2
        first_scan["Citracer Branch ID"] = "fdw-branch-1"
        second_scan["Citracer Branch ID"] = "fdw-branch-2"
        second_scan["Relation Name"] = "events_archive"
        bundle["gac_plan"]["Plan"]["Plans"] = [first_scan, second_scan]
        branch_common = {
            "server_oid": 19001,
            "async_capable": True,
            "fetch_size": 1000,
            "fetch_batch_count": 2,
            "rescan_count": 0,
            "async_handoff_count": 0,
            "availability": "observed",
            "reason_code": None,
            "coverage": {
                "status": "complete",
                "sample_error_count": 0,
                "async_handoff_count": 0,
            },
            "socket_cookie": 99,
            "local_address": "10.0.0.1",
            "local_port": 44000,
            "remote_address": "10.0.0.10",
            "remote_port": 5432,
        }
        branches = [
            {
                **branch_common,
                "branch_id": "fdw-branch-1",
                "cursor_number": 1,
                "bytes_received": 700000,
            },
            {
                **branch_common,
                "branch_id": "fdw-branch-2",
                "cursor_number": 2,
                "bytes_received": 300000,
            },
        ]
        bundle["gac_network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "availability": "observed",
            "byte_semantics": "tcp_application_stream_bytes",
            "coverage": {"status": "complete"},
            "total_bytes_received": 1000000,
            "endpoints": [
                {
                    "socket_cookie": 99,
                    "remote_address": "10.0.0.10",
                    "remote_port": 5432,
                    "bytes_received": 1000000,
                    "bytes_acked": 0,
                }
            ],
            "fdw_branches": branches,
            "reconciliation": {
                "branch_bytes_received": 1000000,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        network_nodes = [
            node
            for node in graph["nodes"]
            if node["kind"] == "fdw_network_observation"
        ]
        dispatches = [node for node in graph["nodes"] if node["kind"] == "fdw_dispatch"]

        self.assertEqual(
            {
                node["attributes"]["fdw_branch_id"]:
                    node["attributes"]["bytes_received"]["value"]
                for node in network_nodes
            },
            {"fdw-branch-1": 700000, "fdw-branch-2": 300000},
        )
        self.assertEqual(
            {
                node["attributes"]["fdw_branch_id"]:
                    node["attributes"]["region_to_gac_payload_bytes"]["value"]
                for node in dispatches
            },
            {"fdw-branch-1": 700000, "fdw-branch-2": 300000},
        )
        remote = next(
            domain for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "remote_fdw_path"
        )
        payload = next(
            signal for signal in remote["signals"]
            if signal["name"] == "region_to_gac_payload_bytes"
        )

        self.assertEqual(payload["value"], 1000000.0)
        self.assertEqual(payload["coverage"]["status"], "complete")

    def test_async_fdw_handoff_is_preserved_as_partial_branch_coverage(self) -> None:
        bundle = trace_bundle()
        scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        scan["Citracer Branch ID"] = "fdw-branch-1"
        bundle["gac_network_observation"] = {
            "kind": "linux_tcp_info_query_delta",
            "availability": "observed",
            "byte_semantics": "tcp_application_stream_bytes",
            "coverage": {"status": "complete"},
            "total_bytes_received": 250000,
            "endpoints": [],
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "server_oid": 19001,
                    "cursor_number": 1,
                    "async_capable": True,
                    "fetch_size": 1000,
                    "fetch_batch_count": 2,
                    "rescan_count": 0,
                    "async_handoff_count": 1,
                    "availability": "observed",
                    "reason_code": None,
                    "coverage": {
                        "status": "partial",
                        "sample_error_count": 0,
                        "async_handoff_count": 1,
                    },
                    "socket_cookie": 99,
                    "local_address": "10.0.0.1",
                    "local_port": 44000,
                    "remote_address": "10.0.0.10",
                    "remote_port": 5432,
                    "bytes_received": 250000,
                }
            ],
            "reconciliation": {
                "branch_bytes_received": 250000,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }

        document = build_trace_document(bundle)
        remote = next(
            domain for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "remote_fdw_path"
        )
        payload = next(
            signal for signal in remote["signals"]
            if signal["name"] == "region_to_gac_payload_bytes"
        )

        self.assertEqual(payload["value"], 250000.0)
        self.assertEqual(payload["availability"], "observed")
        self.assertEqual(payload["coverage"]["status"], "partial")

    def test_join_uses_generic_row_ratio_and_withholds_drf(self) -> None:
        bundle = trace_bundle(task_rows=(100, 100))
        for index, worker_plan in enumerate(bundle["worker_actual_plans"], start=1):
            worker_plan["plan"] = plan(
                "Hash Join",
                **{
                    "Actual Rows": 5,
                    "Plans": [
                        {
                            "Node Type": "Seq Scan",
                            "Schema": "public",
                            "Relation Name": f"events_{100 + index}",
                            "Actual Rows": 100,
                        },
                        {
                            "Node Type": "Seq Scan",
                            "Schema": "public",
                            "Relation Name": f"users_{100 + index}",
                            "Actual Rows": 50,
                        },
                    ],
                },
            )

        document = build_trace_document(bundle)
        regime = document["regime_characterization"]
        reduction = {
            signal["metric_id"]: signal
            for domain in regime["domains"]
            if domain["domain_id"] == "regional_reduction"
            for signal in domain["signals"]
        }

        self.assertEqual(regime["row_flow_semantics"]["semantic_scope"], "join")
        self.assertEqual(reduction["regional_input_rows"]["value"], 300.0)
        self.assertEqual(
            reduction["regional_input_to_output_rows_ratio"]["value"], 30.0
        )
        self.assertIsNone(reduction["drf_rows"]["value"])
        self.assertEqual(reduction["drf_rows"]["availability"], "not_applicable")
        self.assertEqual(reduction["join_output_rows"]["value"], 10.0)
        self.assertEqual(reduction["side_a_scan_rows"]["value"], 200.0)
        self.assertEqual(reduction["side_b_scan_rows"]["value"], 100.0)
        self.assertEqual(
            [item["relation_family"] for item in regime["regional_input_breakdown"]],
            ["public.events", "public.users"],
        )

    def test_repartition_consumer_rows_are_not_counted_as_base_scan_rows(self) -> None:
        bundle = trace_bundle()
        for worker_plan in bundle["worker_actual_plans"]:
            worker_plan["plan"] = plan(
                "Merge Join",
                **{
                    "Actual Rows": 5,
                    "Temp Written Blocks": 10,
                    "Plans": [
                        {
                            "Node Type": "Function Scan",
                            "Function Name": "read_intermediate_results",
                            "Actual Rows": 80,
                        },
                        {
                            "Node Type": "Function Scan",
                            "Function Name": "read_intermediate_results",
                            "Actual Rows": 20,
                        },
                    ],
                },
            )

        document = build_trace_document(bundle)
        domains = {
            domain["domain_id"]: {
                signal["metric_id"]: signal for signal in domain["signals"]
            }
            for domain in document["regime_characterization"]["domains"]
        }

        self.assertIsNone(domains["regional_reduction"]["regional_input_rows"]["value"])
        self.assertIsNone(domains["regional_reduction"]["drf_rows"]["value"])
        self.assertEqual(
            domains["repartition_locality"]["side_a_partitioned_rows"]["value"],
            160.0,
        )
        self.assertEqual(
            domains["repartition_locality"]["side_b_partitioned_rows"]["value"],
            40.0,
        )
        self.assertEqual(
            domains["repartition_locality"]["target_partition_input_rows"]["value"],
            200.0,
        )
        self.assertAlmostEqual(
            domains["repartition_locality"][
                "consumer_temp_blocks_per_input_row"
            ]["value"],
            20 / 201,
        )

    def test_repartition_row_coverage_uses_planned_final_task_count(self) -> None:
        bundle = trace_bundle()
        regional = bundle["regional_plans"][0]
        regional["citus_internal_stage_plans"] = [
            {
                "capture_role": "citus_stage_plan",
                "nesting_level": 1,
                "plan": {
                    "Plan": {
                        "Node Type": "Custom Scan",
                        "Custom Plan Provider": "Citus Adaptive",
                        "Distributed Query": {
                            "Job": {
                                "Task Count": 3,
                                "Dependent Jobs": [
                                    {"Map Task Count": 2, "Merge Task Count": 3}
                                ],
                            }
                        },
                    }
                },
            }
        ]
        for worker_plan in bundle["worker_actual_plans"]:
            worker_plan["plan"] = plan(
                "Merge Join",
                **{
                    "Actual Rows": 5,
                    "Plans": [
                        {
                            "Node Type": "Function Scan",
                            "Function Name": "read_intermediate_results",
                            "Actual Rows": 80,
                        },
                        {
                            "Node Type": "Function Scan",
                            "Function Name": "read_intermediate_results",
                            "Actual Rows": 20,
                        },
                    ],
                },
            )

        document = build_trace_document(bundle)
        signals = {
            signal["metric_id"]: signal
            for domain in document["regime_characterization"]["domains"]
            for signal in domain["signals"]
        }

        self.assertEqual(signals["join_output_rows"]["value"], 10.0)
        self.assertEqual(signals["join_output_rows"]["coverage"]["status"], "partial")
        self.assertEqual(
            signals["target_partition_input_rows"]["coverage"]["status"],
            "partial",
        )

    def test_distinguishes_fdw_inclusive_time_from_aligned_wall_overlap(self) -> None:
        bundle = trace_bundle()
        first_region = bundle["regional_plans"][0]
        first_region["normalized_started_at_unix"] = 1000.002
        first_region["normalized_finished_at_unix"] = 1000.022

        second_sql = (
            "SELECT tenant_id, count(*) FROM public.events "
            "WHERE tenant_id > 0 GROUP BY tenant_id"
        )
        second_scan = deepcopy(bundle["gac_plan"]["Plan"]["Plans"][0])
        second_scan["Remote SQL"] = second_sql
        second_scan["Schema"] = "fdw_us"
        second_scan["Actual Total Time"] = 15
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        second_region = deepcopy(first_region)
        second_region["region"] = "us"
        second_region["global_pid"] = "2001"
        second_region["coordinator_pid"] = "6001"
        second_region["application_name"] = "trace-a-us"
        second_region["source_remote_sql"] = second_sql
        second_region["normalized_started_at_unix"] = 1000.005
        second_region["normalized_finished_at_unix"] = 1000.020
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        bundle["regional_plans"].append(second_region)

        document = build_trace_document(bundle)
        remote = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "remote_fdw_path"
        )
        signals = {item["metric_id"]: item for item in remote["signals"]}

        self.assertAlmostEqual(
            signals["fdw_inclusive_time_sum_over_root"]["value"], 1.4
        )
        self.assertAlmostEqual(
            signals["fdw_longest_branch_time_over_root"]["value"], 0.8
        )
        self.assertAlmostEqual(
            signals["fdw_observed_interval_union_over_root"]["value"], 0.8
        )
        self.assertAlmostEqual(signals["fdw_observed_overlap"]["value"], 15.0)

    def test_text_can_expand_actual_worker_plans(self) -> None:
        document = build_trace_document(trace_bundle())
        summary = render_text(document, task_mode="summary")
        expanded = render_text(document, task_mode="all")

        self.assertIn("citus_tasks: 2", summary)
        self.assertNotIn("actual worker execution", summary)
        self.assertIn("actual worker execution", expanded)
        self.assertIn("worker_operator Seq Scan", expanded)
        self.assertNotIn(" = None ", summary)

    def test_document_is_json_serializable_and_validates(self) -> None:
        document = build_trace_document(trace_bundle())
        encoded = json.dumps(document)
        decoded = json.loads(encoded)

        self.assertTrue(validate_trace_document(decoded)["valid"])

    def test_rejects_obsolete_trace_contracts(self) -> None:
        obsolete = build_trace_document(trace_bundle())
        obsolete["schema_version"] = "citracer-trace-document-v4"

        with self.assertRaisesRegex(
            TraceContractError, "unsupported trace document schema"
        ):
            prepare_trace_document(obsolete)

    def test_completes_missing_critical_path_in_current_document(self) -> None:
        current = build_trace_document(trace_bundle())
        current["temporal_execution_view"].pop("critical_path")

        upgraded = prepare_trace_document(current)

        critical_path = upgraded["temporal_execution_view"]["critical_path"]
        self.assertIn(critical_path["status"], {"complete", "partial", "unavailable"})
        self.assertEqual(
            critical_path["method"],
            "interval_latest_completion_chain_on_runtime_dag",
        )
        self.assertEqual(
            upgraded["canonical_snapshot"]["time"]["critical_path"], critical_path
        )

    def test_backfills_execution_account_in_current_document(self) -> None:
        current = build_trace_document(trace_bundle())
        current.pop("execution_account")

        upgraded = prepare_trace_document(current)

        self.assertEqual(
            upgraded["execution_account"]["schema"], "citracer-execution-account"
        )
        self.assertEqual(
            upgraded["execution_account"]["trace"]["trace_token"],
            current["trace_token"],
        )

    def test_backfills_current_account_without_distribution_comparisons(self) -> None:
        current = build_trace_document(trace_bundle())
        current["execution_account"]["ledgers"]["distribution"].pop(
            "comparison_groups"
        )

        upgraded = prepare_trace_document(current)

        self.assertIsInstance(
            upgraded["execution_account"]["ledgers"]["distribution"][
                "comparison_groups"
            ],
            list,
        )

    def test_identifies_fdw_region_from_join_relations_field(self) -> None:
        bundle = trace_bundle()
        foreign_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        foreign_scan.pop("Schema")
        foreign_scan.pop("Relation Name")
        foreign_scan["Relations"] = (
            "Aggregate on ((fdw_eu.events e) INNER JOIN (fdw_eu.users u))"
        )

        document = build_trace_document(bundle)
        dispatch = next(
            node
            for node in document["operator_execution_graph"]["nodes"]
            if node["kind"] == "fdw_dispatch"
        )

        self.assertEqual(dispatch["attributes"]["region"], "eu")
        self.assertEqual(
            document["operator_execution_graph"]["coverage"]["fdw_dispatch"]["status"],
            "complete",
        )

    def test_auxiliary_worker_plan_does_not_change_query_spill(self) -> None:
        bundle = trace_bundle()
        bundle["worker_actual_plans"].append(
            {
                "region": "eu",
                "global_pid": "1001",
                "worker_pid": "7999",
                "query_id": "9999",
                "query_text": "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ",
                "worker_endpoint": "10.0.0.1",
                "worker_host": "eu-worker-1",
                "plan": {
                    "Plan": {
                        "Node Type": "Result",
                        "Actual Rows": 1,
                        "Actual Total Time": 1,
                        "Temp Written Blocks": 99,
                    }
                },
            }
        )
        document = build_trace_document(bundle)
        spill = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "disk_spill"
        )
        signals = {item["name"]: item["value"] for item in spill["signals"]}

        self.assertEqual(signals["spill_operator_count"], 0)
        self.assertEqual(signals["statement_temp_written_blocks_max"], 0)
        self.assertEqual(signals["max_operator_temp_written_blocks"], 0)

    def test_nested_worker_statement_does_not_duplicate_statement_root_temp(self) -> None:
        bundle = trace_bundle()
        nested = deepcopy(bundle["worker_actual_plans"][0])
        nested.update(
            {
                "worker_pid": "9911",
                "query_id": "9912",
                "query_text": (
                    "SELECT count(*) FROM public.events_102 "
                    "WHERE tenant_id > 0"
                ),
            }
        )
        nested["plan"]["Plan"]["Temp Written Blocks"] = 999
        bundle["worker_actual_plans"].append(nested)

        document = build_trace_document(bundle)
        spill = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "disk_spill"
        )
        signals = {item["name"]: item for item in spill["signals"]}
        measurements = document["regime_characterization"][
            "statement_resource_measurements"
        ]

        self.assertEqual(
            document["operator_execution_graph"]["coverage"][
                "actual_worker_plans"
            ]["nested_worker_executions"],
            1,
        )
        self.assertEqual(len(measurements), 4)
        self.assertEqual(signals["statement_temp_written_blocks_max"]["value"], 0)
        self.assertEqual(signals["statement_spill_count"]["value"], 0)

    def test_zero_spill_is_complete_only_with_full_plan_and_hook_coverage(self) -> None:
        bundle = trace_bundle()
        bundle["instrumentation"]["capture_quality"] = {
            "status": "complete",
            "hook_loss_nodes": [],
            "hook_loss_unknown_nodes": [],
        }

        document = build_trace_document(bundle)
        spill = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "disk_spill"
        )
        signals = {item["name"]: item for item in spill["signals"]}

        self.assertEqual(spill["evidence_status"], "complete")
        self.assertEqual(spill["coverage"]["worker_plans"]["status"], "complete")
        self.assertEqual(spill["coverage"]["worker_buffers"]["status"], "complete")
        self.assertEqual(signals["spill_operator_count"]["value"], 0)
        self.assertEqual(signals["spill_operator_count"]["availability"], "observed")
        self.assertEqual(
            signals["spill_operator_count"]["coverage"]["status"], "complete"
        )

    def test_missing_worker_plan_keeps_zero_spill_partial(self) -> None:
        bundle = trace_bundle()
        bundle["instrumentation"]["capture_quality"] = {
            "status": "complete",
            "hook_loss_nodes": [],
            "hook_loss_unknown_nodes": [],
        }
        bundle["worker_actual_plans"] = bundle["worker_actual_plans"][:1]

        document = build_trace_document(bundle)
        spill = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "disk_spill"
        )
        signals = {item["name"]: item for item in spill["signals"]}

        self.assertEqual(spill["evidence_status"], "partial")
        self.assertEqual(spill["coverage"]["worker_plans"]["expected"], 2)
        self.assertEqual(spill["coverage"]["worker_plans"]["observed"], 1)
        self.assertEqual(signals["spill_operator_count"]["value"], 0)
        self.assertEqual(signals["spill_operator_count"]["availability"], "observed")
        self.assertEqual(
            signals["spill_operator_count"]["coverage"]["status"], "partial"
        )

    def test_temp_blocks_are_not_summed_across_parent_and_child(self) -> None:
        bundle = trace_bundle()
        worker_root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
        worker_scan = worker_root["Plans"][0]
        worker_root["Temp Written Blocks"] = 128
        worker_scan["Temp Written Blocks"] = 128
        worker_root["Sort Method"] = "external merge"
        worker_scan["Hash Batches"] = 4

        document = build_trace_document(bundle)
        spill = next(
            domain
            for domain in document["regime_characterization"]["domains"]
            if domain["domain_id"] == "disk_spill"
        )
        signals = {item["name"]: item for item in spill["signals"]}

        self.assertNotIn("temp_written_blocks_sum", signals)
        self.assertEqual(
            signals["statement_temp_written_blocks_max"]["value"], 128
        )
        self.assertEqual(
            signals["max_operator_temp_written_blocks"]["value"], 128
        )
        measurements = document["regime_characterization"][
            "statement_resource_measurements"
        ]
        self.assertTrue(measurements)
        self.assertTrue(
            all(
                item["measurement_id"].startswith("statement-resource:")
                for item in measurements
            )
        )
        self.assertEqual(
            signals["statement_temp_written_blocks_max"]["inputs"],
            {
                "statement_resource_measurements_ref": (
                    "regime_characterization.statement_resource_measurements"
                ),
                "statement_count": len(measurements),
            },
        )
        self.assertEqual(signals["external_sort_operator_count"]["value"], 1)
        self.assertEqual(signals["multi_batch_hash_operator_count"]["value"], 1)

    def test_keeps_two_remote_statements_that_share_one_regional_pid(self) -> None:
        bundle = trace_bundle()
        second_sql = (
            "SELECT tenant_id, count(*) FROM public.events "
            "WHERE tenant_id > 10 GROUP BY tenant_id"
        )
        second_task_sql = (
            "SELECT tenant_id, count(*) FROM public.events_102 "
            "WHERE tenant_id > 10 GROUP BY tenant_id"
        )
        second_scan = deepcopy(bundle["gac_plan"]["Plan"]["Plans"][0])
        second_scan["Remote SQL"] = second_sql
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        second_region = deepcopy(bundle["regional_plans"][0])
        second_region["source_remote_sql"] = second_sql
        second_region["started_at_unix"] = 1000.023
        second_region["finished_at_unix"] = 1000.043
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        for index, original in enumerate(
            bundle["regional_plans"][0]["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"],
            start=1,
        ):
            task = deepcopy(original)
            task["Task ID"] = str(100 + index)
            task["Query"] = second_task_sql.replace("102", str(101 + index))
            second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"].append(task)
        bundle["regional_plans"].append(second_region)

        for index, original in enumerate(deepcopy(bundle["worker_actual_plans"]), start=1):
            original["worker_pid"] = str(8100 + index)
            original["query_id"] = str(9100 + index)
            original["query_text"] = second_task_sql.replace("102", str(101 + index))
            original["started_at_unix"] = 1000.025 + index * 0.001
            original["finished_at_unix"] = 1000.038 + index * 0.002
            bundle["worker_actual_plans"].append(original)

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        regional_executions = [
            node for node in graph["nodes"] if node["kind"] == "regional_execution"
        ]

        self.assertEqual(len(regional_executions), 2)
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["matched"], 2)
        self.assertEqual(graph["coverage"]["actual_worker_plans"]["matched_tasks"], 4)
        self.assertEqual(
            document["temporal_execution_view"]["coverage"]["regional_wall_clock"],
            {"observed": 2, "expected": 2},
        )

    def test_matches_repeated_same_region_sql_by_fdw_cursor_number(self) -> None:
        bundle = trace_bundle()
        first_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        first_scan["Citracer Branch ID"] = "fdw-branch-1"
        first_scan["Citracer Cursor Number"] = 1
        second_scan = deepcopy(first_scan)
        second_scan["Citracer Branch ID"] = "fdw-branch-2"
        second_scan["Citracer Cursor Number"] = 2
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        first_region = bundle["regional_plans"][0]
        first_region["fdw_cursor_number"] = 1
        second_region = deepcopy(first_region)
        second_region["fdw_cursor_number"] = 2
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        bundle["regional_plans"].append(second_region)

        graph = build_trace_document(bundle)["operator_execution_graph"]
        nodes = {node["id"]: node for node in graph["nodes"]}
        matches = [
            edge for edge in graph["edges"] if edge["relation"] == "dispatches_to"
        ]

        self.assertEqual(len(matches), 2)
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["matched"], 2)
        for edge in matches:
            self.assertEqual(
                nodes[edge["source"]]["attributes"]["fdw_cursor_number"],
                nodes[edge["target"]]["attributes"]["fdw_cursor_number"],
            )
            self.assertEqual(
                edge["attributes"]["correlation_method"],
                "postgres_fdw_cursor_number_and_exact_remote_sql",
            )

    def test_matches_repeated_identical_tasks_by_backend_statement_order(self) -> None:
        bundle = trace_bundle()
        first_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        first_scan["Citracer Branch ID"] = "fdw-branch-1"
        first_scan["Citracer Cursor Number"] = 1
        second_scan = deepcopy(first_scan)
        second_scan["Citracer Branch ID"] = "fdw-branch-2"
        second_scan["Citracer Cursor Number"] = 2
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        first_region = bundle["regional_plans"][0]
        first_region["fdw_cursor_number"] = 1
        first_region["backend_statement_sequence"] = 10
        second_region = deepcopy(first_region)
        second_region["fdw_cursor_number"] = 2
        second_region["backend_statement_sequence"] = 20
        second_region["plan"]["Plan"]["Actual Total Time"] = 19
        bundle["regional_plans"].append(second_region)

        originals = deepcopy(bundle["worker_actual_plans"])
        repeated_workers = []
        for worker_ordinal, original in enumerate(originals, start=1):
            original["backend_lineage_id"] = f"worker-lineage-{worker_ordinal}"
            original["backend_statement_sequence"] = 100
            repeated = deepcopy(original)
            repeated["backend_statement_sequence"] = 200
            repeated_workers.extend((original, repeated))
        bundle["worker_actual_plans"] = repeated_workers

        graph = build_trace_document(bundle)["operator_execution_graph"]
        matches = [
            edge
            for edge in graph["edges"]
            if edge["relation"] == "actual_worker_execution"
        ]

        self.assertEqual(len(matches), 4)
        self.assertEqual(graph["coverage"]["actual_worker_plans"]["matched_tasks"], 4)
        self.assertEqual(graph["coverage"]["actual_worker_plans"]["ambiguous"], 0)
        self.assertEqual(
            {edge["attributes"]["correlation_method"] for edge in matches},
            {"task_occurrence_order_within_backend_lineages"},
        )
        self.assertEqual(
            {
                edge["attributes"]["candidate_refinement"]["occurrence"]
                for edge in matches
            },
            {1, 2},
        )

    def test_direct_gpid_retains_equivalent_branches_as_bounded_group(self) -> None:
        bundle = trace_bundle()
        first_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        second_scan = deepcopy(first_scan)
        bundle["gac_plan"]["Plan"]["Plans"].append(second_scan)

        first_region = bundle["regional_plans"][0]
        first_region.update(
            {
                "fdw_cursor_number": 1,
                "global_pid_correlation_method": "direct_citus_backend_gpid",
                "backend_lineage_id": "eu-coord:16384:5001:900.0",
                "backend_statement_sequence": 10,
            }
        )
        second_region = deepcopy(first_region)
        second_region["fdw_cursor_number"] = 2
        second_region["backend_statement_sequence"] = 20
        second_region["plan"]["Plan"]["Actual Total Time"] = 19
        bundle["regional_plans"].append(second_region)

        repeated_workers = []
        for ordinal, original in enumerate(bundle["worker_actual_plans"], start=1):
            first = deepcopy(original)
            first["backend_lineage_id"] = f"worker-{ordinal}-a"
            first["backend_statement_sequence"] = 1
            second = deepcopy(original)
            second["backend_lineage_id"] = f"worker-{ordinal}-b"
            second["backend_statement_sequence"] = 1
            repeated_workers.extend((first, second))
        bundle["worker_actual_plans"] = repeated_workers

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        group_edges = [
            edge
            for edge in graph["edges"]
            if edge["relation"] == "group_scoped_worker_execution"
        ]

        self.assertEqual(len(group_edges), 4)
        self.assertEqual(
            graph["coverage"]["actual_worker_plans"]["attribution_status"],
            "bounded",
        )
        self.assertEqual(graph["coverage"]["actual_worker_plans"]["missing_tasks"], 0)
        self.assertEqual(
            document["evidence_coverage"]["identity"]["attribution_status"],
            "bounded_to_equivalent_execution_group",
        )

    def test_repeated_same_region_sql_without_cursor_identity_stays_ambiguous(self) -> None:
        bundle = trace_bundle()
        first_scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        bundle["gac_plan"]["Plan"]["Plans"].append(deepcopy(first_scan))

        first_region = bundle["regional_plans"][0]
        second_region = deepcopy(first_region)
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        bundle["regional_plans"].append(second_region)

        graph = build_trace_document(bundle)["operator_execution_graph"]

        self.assertEqual(graph["coverage"]["fdw_dispatch"]["matched"], 0)
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["ambiguous"], 2)
        self.assertFalse(
            any(edge["relation"] == "dispatches_to" for edge in graph["edges"])
        )

    def test_rescanned_fdw_cursor_matches_all_single_session_regional_executions_without_double_counting(
        self,
    ) -> None:
        from citracer.analysis.physical_trace_view import project as project_ptv
        from citracer.analysis.trace_ir import build_tir
        from citracer.reconstruction.logical import build_logical_graph

        bundle = trace_bundle()
        scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        scan["Citracer Branch ID"] = "fdw-branch-1"
        scan["Citracer Cursor Number"] = 10
        scan["Actual Rows"] = 4
        scan["Actual Loops"] = 3
        bundle["execution_context"] = {
            "topology": {
                "logical_regions": ["eu"],
                "nodes": [
                    {
                        "node_id": "eu-coord-1",
                        "node_role": "coordinator",
                        "logical_region": "eu",
                        "database_endpoint": "10.0.0.20:5432",
                    }
                ],
            }
        }
        bundle["gac_network_observation"] = {
            "availability": "observed",
            "total_bytes_received": 1500,
            "byte_semantics": (
                "tcp_application_stream_bytes_including_postgresql_protocol_and_tls_framing_excluding_ip_tcp_headers"
            ),
            "fdw_branches": [
                {
                    "branch_id": "fdw-branch-1",
                    "server_oid": 16400,
                    "cursor_number": 10,
                    "async_capable": False,
                    "fetch_size": 10000,
                    "fetch_batch_count": 3,
                    "rescan_count": 3,
                    "async_handoff_count": 0,
                    "availability": "observed",
                    "coverage": {"status": "complete", "sample_error_count": 0, "async_handoff_count": 0},
                    "local_address": "10.0.0.10",
                    "local_port": 40001,
                    "remote_address": "10.0.0.20",
                    "remote_port": 5432,
                    "bytes_received": 1500,
                }
            ],
            "reconciliation": {
                "branch_bytes_received": 1500,
                "unattributed_bytes_received": 0,
                "branch_overage_bytes_received": 0,
            },
        }
        first_region = bundle["regional_plans"][0]
        first_region["fdw_cursor_number"] = 10
        first_region["backend_lineage_id"] = "eu-coord-1:16384:7001:1000.0"
        first_region["backend_statement_sequence"] = 10
        first_region["regional_statement_instance_id"] = "eu-coord-1:16384:7001:1000.0:10"
        first_region["plan"]["Plan"]["Actual Rows"] = 4
        first_region["plan"]["Plan"]["Actual Loops"] = 1
        second_region = deepcopy(first_region)
        second_region["backend_statement_sequence"] = 11
        second_region["regional_statement_instance_id"] = "eu-coord-1:16384:7001:1000.0:11"
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Task Count"] = 0
        third_region = deepcopy(first_region)
        third_region["backend_statement_sequence"] = 12
        third_region["regional_statement_instance_id"] = "eu-coord-1:16384:7001:1000.0:12"
        third_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        third_region["plan"]["Plan"]["Distributed Query"]["Job"]["Task Count"] = 0
        bundle["regional_plans"] = [first_region, second_region, third_region]

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        self.assertTrue(document["validation"]["valid"])
        self.assertTrue(document["validation"]["complete"])
        self.assertEqual(document["validation"]["issue_count"], 0)
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["status"], "complete")
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["matched"], 1)
        self.assertEqual(
            graph["coverage"]["fdw_dispatch"]["matched_regional_executions"], 3
        )
        self.assertEqual(
            document["evidence_coverage"]["identity"]["matched_fdw_dispatches"], 1
        )
        self.assertEqual(
            document["evidence_coverage"]["identity"]["matched_regional_executions"], 3
        )

        # Boundary accounting must not triple-count bytes, rows, or fetch batches.
        ea = document["execution_account"]
        tb = ea["ledgers"]["dataflow"]["typed_boundaries"]
        reg_to_gac = [r for r in tb["records"] if r["boundary_kind"] == "region_to_gac"]
        self.assertEqual(len(reg_to_gac), 1)
        self.assertEqual(reg_to_gac[0]["counts"], {"fdw_branch_count": 1, "regional_execution_count": 3})
        self.assertEqual(reg_to_gac[0]["dimensions"]["bytes"]["value"], 1500.0)
        self.assertEqual(reg_to_gac[0]["dimensions"]["rows"]["value"], 12.0)
        self.assertEqual(reg_to_gac[0]["dimensions"]["fetch_batches"]["value"], 3.0)
        self.assertEqual(ea["ledgers"]["dataflow"]["reconciliation"]["status"], "consistent")
        self.assertEqual(
            ea["ledgers"]["coordinators"]["by_region"]["eu"]["outgoing_gac_boundaries"]["dimensions"]["bytes"]["value"],
            1500.0,
        )

        # Determinism: reversed regional plan input order produces identical logical graph.
        reversed_bundle = deepcopy(bundle)
        reversed_bundle["regional_plans"].reverse()
        self.assertEqual(
            build_logical_graph(bundle), build_logical_graph(reversed_bundle)
        )

        # Trace IR and Physical Trace View attribute and resolve the rescanned branch.
        ir_tables = build_tir(document)
        self.assertEqual(len(ir_tables["paths"]), 1)
        self.assertEqual(ir_tables["paths"][0]["attribution"], "attributed")
        self.assertEqual(ir_tables["paths"][0]["coordinator_output_rows"], 12.0)
        self.assertEqual(len(ir_tables["paths"][0]["candidate_coordinator_ids"]), 3)
        from citracer.analysis.trace_view import project as project_tv
        tv = project_tv(ir_tables)
        self.assertNotEqual(tv["paths"][0]["view_status"], "unresolved")
        self.assertEqual(tv["paths"][0]["coordinator_output_rows"], 12.0)
        ptv = project_ptv(ir_tables)
        self.assertEqual(ptv["fdw"][0]["node_identity_status"], "resolved")
        self.assertEqual(ptv["fdw"][0]["attribution"], "attributed")
        fdw_flows = [f for f in ptv["flows"] if f["bytes"] == 1500.0]
        self.assertEqual(len(fdw_flows), 1)
        self.assertEqual(fdw_flows[0]["attribution"], "attributed")

    def test_rescanned_fdw_cursor_across_different_backends_stays_ambiguous(self) -> None:
        bundle = trace_bundle()
        scan = bundle["gac_plan"]["Plan"]["Plans"][0]
        scan["Citracer Branch ID"] = "fdw-branch-1"
        scan["Citracer Cursor Number"] = 10
        first_region = bundle["regional_plans"][0]
        first_region["fdw_cursor_number"] = 10
        first_region["backend_lineage_id"] = "eu-coord-1:16384:7001:1000.0"
        first_region["backend_statement_sequence"] = 10
        second_region = deepcopy(first_region)
        second_region["backend_lineage_id"] = "eu-coord-1:16384:7002:1000.0"
        second_region["backend_statement_sequence"] = 10
        second_region["plan"]["Plan"]["Distributed Query"]["Job"]["Tasks"] = []
        bundle["regional_plans"] = [first_region, second_region]

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        self.assertFalse(document["validation"]["complete"])
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["matched"], 0)
        self.assertEqual(graph["coverage"]["fdw_dispatch"]["ambiguous"], 1)


if __name__ == "__main__":
    unittest.main()
