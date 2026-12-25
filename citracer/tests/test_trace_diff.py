from __future__ import annotations

import unittest

from citracer.trace.document import build_trace_document
from citracer.core.evidence import OutputPolicy
from citracer.comparison.trace_diff import build_alignment_contract, build_trace_diff_result
from tests.fixtures import trace_bundle


class TraceDiffResultTest(unittest.TestCase):
    def test_comparison_does_not_require_a_declared_action(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle(task_rows=(90, 110))
        after_bundle["trace_token"] = "trace-after"
        after_bundle["regional_plans"][0]["application_name"] = "trace-after-eu"
        after = build_trace_document(after_bundle)

        result = build_trace_diff_result(before, after)

        self.assertEqual(result["schema_version"], "citracer-trace-diff-result-v1")
        self.assertIsNone(result["transition_manifest"]["declared_action"])
        self.assertEqual(
            result["transition_manifest"]["result_contract"]["status"],
            "not_checked",
        )
        self.assertEqual(result["alignment"]["level"], "path_exact")
        self.assertTrue(result["alignment"]["same_plan_fingerprint"])
        self.assertEqual(
            result["alignment"]["scopes"]["operators"]["level"], "path_exact"
        )
        self.assertEqual(
            result["alignment"]["scopes"]["task_placement"]["level"],
            "identity_exact",
        )
        self.assertEqual(result["construction_status"]["status"], "complete")
        self.assertEqual(result["comparability"]["level"], "outcome_only")
        analysis = result["semantic_analysis"]
        self.assertEqual(
            analysis["schema_version"], "citracer-transition-analysis-v1"
        )
        self.assertNotIn("declared_action_evidence", analysis)
        self.assertNotIn("invariants", analysis)

    def test_opaque_action_and_observed_context_change_remain_separate(self) -> None:
        before_bundle = trace_bundle()
        before_bundle["execution_context"] = execution_context("4MB")
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-after"
        after_bundle["regional_plans"][0]["application_name"] = "trace-after-eu"
        after_bundle["execution_context"] = execution_context("64MB")
        before = build_trace_document(before_bundle)
        after = build_trace_document(after_bundle)

        result = build_trace_diff_result(
            before,
            after,
            {
                "logical_question_id": "tenant-count",
                "declared_action": {
                    "action_id": "change-17",
                    "label": "Povećana memorija za agregaciju",
                },
                "result_contract": {
                    "status": "equivalent",
                    "before_signature": "same",
                    "after_signature": "same",
                },
            },
        )

        action = result["transition_manifest"]["declared_action"]
        self.assertEqual(action["action_id"], "change-17")
        self.assertNotIn("work_mem", str(action))
        self.assertNotEqual(
            result["context_diff"]["before_context_id"],
            result["context_diff"]["after_context_id"],
        )
        work_mem_changes = [
            item
            for item in result["context_diff"]["changes"]
            if "work_mem" in item["path"]
        ]
        self.assertEqual(len(work_mem_changes), 1)
        self.assertEqual(work_mem_changes[0]["before"], "4MB")
        self.assertEqual(work_mem_changes[0]["after"], "64MB")
        self.assertEqual(result["construction_status"]["status"], "complete")
        self.assertTrue(result["comparability"]["performance_comparable"])
        analysis = result["semantic_analysis"]
        self.assertIn(
            "execution_context_changed",
            {item["phenomenon"] for item in analysis["observations"]},
        )

    def test_declared_action_label_cannot_change_physical_diff(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle(task_rows=(90, 110))
        after_bundle["trace_token"] = "trace-after"
        after_bundle["regional_plans"][0]["application_name"] = "trace-after-eu"
        after = build_trace_document(after_bundle)

        without_action = build_trace_diff_result(before, after)
        with_misleading_action = build_trace_diff_result(
            before,
            after,
            {
                "declared_action": {
                    "label": "Moved aggregation into every region"
                }
            },
        )

        self.assertEqual(
            without_action["account_diff"], with_misleading_action["account_diff"]
        )
        self.assertEqual(
            without_action["semantic_analysis"],
            with_misleading_action["semantic_analysis"],
        )
        self.assertEqual(without_action["changes"], with_misleading_action["changes"])

    def test_changed_plan_expression_is_not_exact_alignment(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-filtered"
        after_bundle["regional_plans"][0]["application_name"] = (
            "trace-filtered-eu"
        )
        after_bundle["worker_actual_plans"][0]["plan"]["Plan"]["Plans"][0][
            "Filter"
        ] = "tenant_id > 10"
        after = build_trace_document(after_bundle)

        result = build_trace_diff_result(before, after)

        self.assertFalse(result["alignment"]["same_plan_fingerprint"])
        self.assertEqual(result["alignment"]["level"], "structural")

    def test_stage_role_alignment_is_used_when_operators_do_not_match(self) -> None:
        before = alignment_document("gac_operator", "Aggregate")
        after = alignment_document("worker_operator", "Seq Scan")
        views = {
            "structural": {
                "operator_alignment": {
                    "summary": {
                        "before_operator_count": 1,
                        "after_operator_count": 1,
                        "identity_exact_match_count": 0,
                        "path_exact_match_count": 0,
                        "structural_match_count": 0,
                    }
                }
            },
            "data_flow": {
                "distributed_stage_diff": {
                    "availability": "complete",
                    "matched_stage_count": 1,
                    "matched_stages": [],
                    "removed_stage_keys": [],
                    "added_stage_keys": [],
                }
            },
            "placement": {"task_placement_diff": {"summary": {}}},
        }

        alignment = build_alignment_contract(before, after, views)

        self.assertEqual(alignment["level"], "semantic_stage")
        stage_scope = alignment["scopes"]["distributed_stages"]
        self.assertEqual(stage_scope["level"], "semantic_stage")
        self.assertEqual(stage_scope["coverage"], 1.0)

    def test_stage_pipeline_and_exchange_deltas_become_typed_changes(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-stage-after"
        after_bundle["regional_plans"][0]["application_name"] = "trace-stage-after-eu"
        after = build_trace_document(after_bundle)
        before["distributed_stage_view"] = stage_view(1024, 500, 2)
        after["distributed_stage_view"] = stage_view(2048, 700, 3)

        result = build_trace_diff_result(before, after)

        change_types = {item["type"] for item in result["changes"]}
        self.assertIn("distributed_stage_metric_changed", change_types)
        self.assertIn("worker_pipeline_metric_changed", change_types)
        self.assertIn("worker_phase_metric_changed", change_types)
        self.assertIn("exchange_channel_metric_changed", change_types)
        stage_changes = [
            item
            for item in result["changes"]
            if item["type"] == "distributed_stage_metric_changed"
        ]
        self.assertEqual(stage_changes[0]["alignment_level"], "semantic_stage")
        self.assertEqual(stage_changes[0]["measurement_kind"], "derived")
        self.assertEqual(len(stage_changes[0]["evidence_refs"]), 2)

    def test_compact_change_set_keeps_full_count_hash_and_identity(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-many-changes"
        after_bundle["regional_plans"][0]["application_name"] = (
            "trace-many-changes-eu"
        )
        after_bundle["gac_plan"]["Plan"]["Plans"].extend(
            {
                "Node Type": "Result",
                "Actual Rows": ordinal,
                "Plan Rows": ordinal + 1,
                "Actual Total Time": ordinal / 10,
            }
            for ordinal in range(1, 70)
        )
        after = build_trace_document(after_bundle)

        compact = build_trace_diff_result(
            before,
            after,
            output_policy=OutputPolicy(detail_item_limit=5),
        )
        full = build_trace_diff_result(
            before,
            after,
            output_policy=OutputPolicy.for_detail_level("full"),
        )

        self.assertTrue(compact["changes_truncated"])
        self.assertEqual(len(compact["changes"]), 5)
        self.assertEqual(compact["change_count"], full["change_count"])
        self.assertEqual(compact["changes_sha256"], full["changes_sha256"])
        self.assertEqual(compact["diff_id"], full["diff_id"])
        self.assertEqual(compact["semantic_analysis"], full["semantic_analysis"])
        analysis = compact["semantic_analysis"]
        structural = next(
            item
            for item in analysis["observations"]
            if item["phenomenon"] == "plan_structure_changed"
        )
        self.assertIn("rule_id", structural)
        self.assertIn("supporting_change_ids", structural)
        self.assertGreater(len(structural["supporting_change_ids"]), 12)
        self.assertNotIn("evidence_refs", structural)
        self.assertNotIn("coverage", analysis)
        self.assertIn("qualitative_transition_signature", analysis)
        self.assertIn("quantitative_transition_vector", analysis)

    def test_repartition_to_colocated_golden_diff_removes_stage_mechanism(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-colocated"
        after_bundle["regional_plans"][0]["application_name"] = "trace-colocated-eu"
        after = build_trace_document(after_bundle)
        before["distributed_stage_view"] = stage_view(4096, 900, 8)
        after["distributed_stage_view"] = {
            "schema_version": "citracer-distributed-stage-view-v4",
            "stages": [],
        }

        result = build_trace_diff_result(
            before,
            after,
            {
                "logical_question_id": "join-mechanism",
                "declared_action": {
                    "action_id": "align-colocation",
                    "label": "Align distributed-table colocation",
                },
                "result_contract": {
                    "status": "equivalent",
                    "before_signature": "same",
                    "after_signature": "same",
                },
            },
        )

        stage_changes = [
            item
            for item in result["changes"]
            if item["type"] == "distributed_stage_removed"
        ]
        self.assertEqual(len(stage_changes), 1)
        observation = next(
            item
            for item in result["semantic_analysis"]["observations"]
            if item["phenomenon"] == "distributed_stage_lifecycle_changed"
        )
        self.assertEqual(observation["rule_id"], "OBS-DISTRIBUTED-STAGE-CHANGE")
        self.assertEqual(observation["alignment_level"], "semantic_stage")
        self.assertIn(stage_changes[0]["change_id"], observation["supporting_change_ids"])
        self.assertEqual(result["comparability"]["level"], "exact")

    def test_context_snapshot_is_content_addressed_and_referenced(self) -> None:
        document = build_trace_document(
            {**trace_bundle(), "execution_context": execution_context("32MB")}
        )

        context = document["context_snapshot"]
        self.assertTrue(context["context_id"].startswith("context:"))
        settings = context["content"]["postgres_settings_by_scope"]["target_backends"]
        self.assertEqual(
            settings["gac"]["effective_settings"]["work_mem"]["value"],
            "32MB",
        )
        self.assertEqual(
            document["canonical_snapshot"]["context"]["context_id"],
            context["context_id"],
        )
        self.assertEqual(
            document["canonical_snapshot"]["context"]["snapshot_ref"],
            "context_snapshot",
        )

    def test_context_snapshot_references_and_projects_hardware_inventory(self) -> None:
        bundle = trace_bundle()
        bundle["execution_context"] = {
            "hardware": {
                "inventory_id": "hardware-cluster:abc123",
                "availability": "observed",
                "nodes": {
                    "gac-1": {
                        "stable": {
                            "memory": {
                                "capacity_bytes": {
                                    "value": 1024,
                                    "availability": "observed",
                                }
                            }
                        },
                        "sampled_state": {
                            "cpu": {"logical_cpus": [{"current_mhz": 2200}]},
                            "network": {
                                "interfaces": [
                                    {
                                        "name": "eth0",
                                        "operstate": "up",
                                        "negotiated_speed_mbps": 10000,
                                        "speed_availability": "observed",
                                        "speed_reason_code": None,
                                    }
                                ]
                            },
                        },
                    }
                },
            }
        }

        context = build_trace_document(bundle)["context_snapshot"]

        self.assertEqual(
            context["content"]["environment_ref"], "hardware-cluster:abc123"
        )
        projected = context["content"]["hardware_configuration"]["nodes"]["gac-1"]
        self.assertEqual(
            projected["stable"]["memory"]["capacity_bytes"]["value"], 1024
        )
        self.assertEqual(
            projected["sampled_link_capacity"]["eth0"]["negotiated_speed_mbps"],
            10000,
        )
        self.assertNotIn("cpu", projected)
        self.assertNotIn("operstate", str(projected))

    def test_context_diff_reports_hardware_values_without_causal_interpretation(self) -> None:
        before_bundle = trace_bundle()
        before_bundle["execution_context"] = hardware_execution_context(
            memory_bytes=2 * 1024**3,
            vcpu_count=2,
            link_speed_mbps=1000,
        )
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "hardware-after"
        after_bundle["regional_plans"][0]["application_name"] = "hardware-after-eu"
        after_bundle["execution_context"] = hardware_execution_context(
            memory_bytes=4 * 1024**3,
            vcpu_count=4,
            link_speed_mbps=10000,
        )

        result = build_trace_diff_result(
            build_trace_document(before_bundle),
            build_trace_document(after_bundle),
        )
        changes = result["context_diff"]["changes"]
        memory = next(item for item in changes if item["path"].endswith("memory.capacity_bytes.value"))
        cpu = next(item for item in changes if item["path"].endswith("cpu.vcpu_count.value"))
        link = next(item for item in changes if item["path"].endswith("eth0.negotiated_speed_mbps"))
        self.assertEqual((memory["before"], memory["after"]), (2 * 1024**3, 4 * 1024**3))
        self.assertEqual((cpu["before"], cpu["after"]), (2, 4))
        self.assertEqual(link["measurement_kind"], "sampled")
        self.assertEqual(memory["interpretation"], "context_value_change_only")
        self.assertNotIn("cause", str(result["context_diff"]).lower())

    def test_context_identity_ignores_collection_timestamp(self) -> None:
        first_bundle = trace_bundle()
        first_bundle["execution_context"] = {
            "postgres_nodes": {
                "gac-1": {
                    "node_role": "gac",
                    "metadata": {
                        "sampled_at_unix": 1.0,
                        "server_version": "18.0",
                        "effective_settings": [{"name": "work_mem", "setting": "4MB"}],
                    },
                }
            }
        }
        second_bundle = trace_bundle()
        second_bundle["trace_token"] = "second"
        second_bundle["regional_plans"][0]["application_name"] = "second-eu"
        second_bundle["execution_context"] = {
            "postgres_nodes": {
                "gac-1": {
                    "node_role": "gac",
                    "metadata": {
                        "sampled_at_unix": 99.0,
                        "server_version": "18.0",
                        "effective_settings": [{"name": "work_mem", "setting": "4MB"}],
                    },
                }
            }
        }

        first = build_trace_document(first_bundle)
        second = build_trace_document(second_bundle)

        self.assertEqual(
            first["context_snapshot"]["context_id"],
            second["context_snapshot"]["context_id"],
        )

    def test_context_diff_ignores_runtime_backend_identity_and_sample_time(self) -> None:
        before_bundle = trace_bundle()
        before_bundle["execution_context"] = runtime_backend_context(
            backend_pid="101", sampled_at_unix=1.0, work_mem="4096"
        )
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "runtime-identity-after"
        after_bundle["regional_plans"][0]["application_name"] = "runtime-identity-after-eu"
        after_bundle["execution_context"] = runtime_backend_context(
            backend_pid="202", sampled_at_unix=2.0, work_mem="4096"
        )

        result = build_trace_diff_result(
            build_trace_document(before_bundle),
            build_trace_document(after_bundle),
        )

        self.assertFalse(result["context_diff"]["changed"])
        self.assertEqual(result["context_diff"]["change_count"], 0)

    def test_context_diff_retains_effective_target_backend_setting_change(self) -> None:
        before_bundle = trace_bundle()
        before_bundle["execution_context"] = runtime_backend_context(
            backend_pid="101", sampled_at_unix=1.0, work_mem="4096"
        )
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "setting-after"
        after_bundle["regional_plans"][0]["application_name"] = "setting-after-eu"
        after_bundle["execution_context"] = runtime_backend_context(
            backend_pid="202", sampled_at_unix=2.0, work_mem="65536"
        )

        result = build_trace_diff_result(
            build_trace_document(before_bundle),
            build_trace_document(after_bundle),
        )

        changes = result["context_diff"]["changes"]
        self.assertTrue(result["context_diff"]["changed"])
        self.assertTrue(any("work_mem" in item["path"] for item in changes))
        self.assertFalse(any("backend_pid" in item["path"] for item in changes))
        self.assertFalse(any("sampled_at_unix" in item["path"] for item in changes))

    def test_empty_context_is_unavailable_and_secrets_are_redacted(self) -> None:
        empty = build_trace_document(trace_bundle())["context_snapshot"]
        secret_bundle = trace_bundle()
        secret_bundle["execution_context"] = {
            "fdw_options": {
                "user_mappings": [
                    {
                        "user": "prof_demo",
                        "options": ["user=remote", "password=do-not-store"],
                    }
                ]
            },
            "external_context": {"api_token": "do-not-store"},
        }
        secret = build_trace_document(secret_bundle)["context_snapshot"]

        self.assertEqual(
            empty["collection"]["postgres_settings"]["availability"],
            "unavailable",
        )
        self.assertNotIn("do-not-store", str(secret))
        self.assertIn("[REDACTED]", str(secret))


def execution_context(work_mem: str) -> dict[str, object]:
    return {
        "query_identity": {"normalized_sql_hash": "same-sql"},
        "target_backend_settings": {
            "gac": {
                "node_id": "gac-1",
                "settings_snapshot_id": f"sha256:{work_mem}",
                "effective_settings": {
                    "work_mem": {"value": work_mem, "source": "session"}
                },
            },
            "regional": [],
            "workers": [],
            "availability": "observed",
        },
    }


def runtime_backend_context(
    *, backend_pid: str, sampled_at_unix: float, work_mem: str
) -> dict[str, object]:
    setting = {
        "work_mem": {
            "value": work_mem,
            "capture_scope": "target_backend",
        }
    }
    return {
        "query_identity": {"normalized_sql_hash": "same-sql"},
        "instrumentation": {
            "collector_transport": "distributed_node_agents",
            "capture_quality": {
                "observed_plan_nodes": 1 if backend_pid == "101" else 0,
            },
            "plan_source_by_node": {
                "eu-worker-1": (
                    "postgres_executor_hook"
                    if backend_pid == "101"
                    else "unavailable"
                )
            },
        },
        "target_backend_settings": {
            "availability": "observed",
            "coverage": {
                "expected_backend_count": 2,
                "observed_backend_count": 2,
                "status": "complete",
            },
            "gac": {
                "backend_pid": backend_pid,
                "node_id": "gac-1",
                "settings_snapshot_id": f"snapshot:{backend_pid}",
                "effective_settings": setting,
            },
            "regional": [],
            "workers": [
                {
                    "backend_pid": backend_pid,
                    "region": "eu",
                    "worker_host": "eu-worker-1",
                    "settings_snapshot_id": f"snapshot:{backend_pid}",
                    "effective_settings": setting,
                }
            ],
        },
        "postgres_nodes": {
            "gac-1": {
                "node_role": "gac",
                "metadata": {
                    "effective_settings": [
                        {
                            "name": "application_name",
                            "setting": f"citracer_agent_metadata_{backend_pid}",
                        },
                        {"name": "work_mem", "setting": "4096"},
                    ]
                },
            }
        },
        "topology": {
            "citus_catalogs": {
                "eu-coord-1": {
                    "availability": "observed",
                    "sampled_at_unix": sampled_at_unix,
                    "nodes": [{"nodeid": 1, "nodename": "eu-worker-1"}],
                }
            }
        },
    }


def hardware_execution_context(
    *, memory_bytes: int, vcpu_count: int, link_speed_mbps: int
) -> dict[str, object]:
    stable = {
        "memory": {
            "capacity_bytes": {
                "value": memory_bytes,
                "availability": "observed",
                "measurement_kind": "observed",
            }
        },
        "cpu": {
            "vcpu_count": {
                "value": vcpu_count,
                "availability": "observed",
                "measurement_kind": "observed",
            }
        },
        "storage": {"devices": []},
        "network": {"interfaces": [{"name": "eth0", "mtu_bytes": 1500}]},
    }
    return {
        "hardware": {
            "inventory_id": f"hardware-cluster:{memory_bytes}:{vcpu_count}",
            "availability": "observed",
            "nodes": {
                "gac-1": {
                    "stable": stable,
                    "sampled_state": {
                        "network": {
                            "interfaces": [
                                {
                                    "name": "eth0",
                                    "negotiated_speed_mbps": link_speed_mbps,
                                    "speed_availability": "observed",
                                    "speed_reason_code": None,
                                }
                            ]
                        }
                    },
                }
            },
            "failures": {},
        }
    }


def alignment_document(kind: str, node_type: str) -> dict[str, object]:
    return {
        "operator_execution_graph": {
            "nodes": [
                {
                    "id": f"{kind}:{node_type}",
                    "kind": kind,
                    "attributes": {
                        "plan_path": [],
                        "properties": {"Node Type": node_type},
                    },
                }
            ],
            "edges": [],
        },
        "distributed_stage_view": {"stages": [{"kind": "repartition_join"}]},
    }


def stage_view(
    materialized_bytes: int, wall_span_ms: int, source_fragment_count: int
) -> dict[str, object]:
    stage_key = "region:eu/kind:repartition_join/ordinal:0/level:1"
    pipeline_key = "region:eu/worker:eu-worker-1"
    return {
        "schema_version": "citracer-distributed-stage-view-v4",
        "stages": [
            {
                "stage_id": f"stage:{materialized_bytes}",
                "comparison_key": stage_key,
                "region": "eu",
                "kind": "repartition_join",
                "observed_worker_execution_count": 2,
                "data_movement": {
                    "materialized_intermediate_result": {
                        "value": materialized_bytes,
                        "unit": "bytes",
                    }
                },
                "phases": [
                    {
                        "kind": "partition_exchange",
                        "exchange_channels": [
                            {
                                "channel_id": f"channel:{materialized_bytes}",
                                "comparison_key": "input:events/destination:0/target:eu-worker-1",
                                "source_partition_count": source_fragment_count,
                                "consumer_execution_node_ids": ["consumer"],
                                "reader_operator_node_ids": ["reader"],
                                "artifact_lifecycle": {
                                    "target_local_replicas": {
                                        "transfer_batch_ids": ["batch"],
                                        "fetch_event_count": source_fragment_count,
                                    }
                                },
                            }
                        ],
                    }
                ],
                "worker_pipelines": [
                    {
                        "worker_pipeline_id": f"pipeline:{materialized_bytes}",
                        "comparison_key": pipeline_key,
                        "execution_count": 2,
                        "backend_session_count": 1,
                        "timing": {
                            "wall_span_ms": wall_span_ms,
                            "summed_execution_ms": wall_span_ms + 100,
                            "peak_concurrency": 2,
                        },
                        "phases": [
                            {
                                "kind": "partition_producer",
                                "execution_count": 2,
                                "timing": {
                                    "wall_span_ms": wall_span_ms,
                                    "summed_execution_ms": wall_span_ms + 100,
                                    "peak_concurrency": 2,
                                },
                                "output": {"actual_rows_sum": materialized_bytes},
                            }
                        ],
                    }
                ],
            }
        ],
    }


if __name__ == "__main__":
    unittest.main()
