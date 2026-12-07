from __future__ import annotations

import math

from citracer.reconstruction.critical_path import build_interval_critical_path
from citracer.analysis.diagnostic_metrics import (
    build_diagnostic_metrics,
    distribution,
    postgres_block_size_bytes,
)
from citracer.trace.document import build_trace_document, prepare_trace_document
from citracer.reconstruction.timeline import concurrency_summary
from tests.fixtures import trace_bundle


def test_postgres_block_size_accepts_target_backend_setting_snapshot() -> None:
    context = {
        "effective_settings": {
            "block_size": {
                "value": "8192",
                "capture_scope": "target_backend",
            }
        }
    }

    assert postgres_block_size_bytes(context) == 8192


def test_operator_and_row_flow_diagnostics_are_entity_scoped() -> None:
    bundle = trace_bundle(task_rows=(100, 300))
    worker_root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
    worker_root["Plan Rows"] = 1
    worker_root["Actual Loops"] = 1
    worker_root["Plans"][0]["Plan Rows"] = 25
    worker_root["Plans"][0]["Actual Loops"] = 2
    worker_root["Plans"][0]["Actual Rows"] = 100

    diagnostic = build_trace_document(bundle)["diagnostic_metrics"]

    cardinality = diagnostic["cardinality_estimation"]
    assert cardinality["operator_count"] == 2
    assert cardinality["observations"][0]["evidence_refs"]
    assert cardinality["observations"][0]["signed_log2_error"] == math.log2(101 / 26)

    boundary = next(
        item
        for item in diagnostic["row_flow"]["observations"]
        if item["parent_operator_type"] == "Aggregate"
        and item["child_operator_type"] == "Seq Scan"
        and item["input_effective_rows"] == 200
    )
    assert boundary["output_effective_rows"] == 5
    assert boundary["row_flow_ratio"] == 6 / 201
    assert boundary["classification"] == "strong_reduction"


def test_task_distribution_reports_separate_skew_and_parallelism_metrics() -> None:
    document = build_trace_document(trace_bundle(task_rows=(100, 300)))
    task_distribution = document["diagnostic_metrics"]["task_distribution"]
    group = task_distribution["groups"][0]

    input_rows = group["dimensions"]["input_rows"]
    assert input_rows["isf"] == 1.5
    assert input_rows["cv"] == 0.5
    assert input_rows["gini"] == 0.25
    assert input_rows["p50"] == 200
    assert input_rows["p95"] == 290
    assert input_rows["maximum"] == 300
    assert input_rows["max_to_p50"] == 1.5
    assert input_rows["sample_size"] == 2
    assert input_rows["quantile_convention"] == "linear_interpolation_h=(n-1)*q"
    assert input_rows["max_to_p50_status"] == "observed"
    assert input_rows["hottest_entity_id"].startswith("citus_task:")
    assert group["straggler"]["straggler_ratio"] == 16 / 15.5
    assert 0 < group["parallelism"]["parallelism_gap"] < 1
    assert "CPU efficiency" in group["parallelism"]["interpretation"]

    worker_scopes = [
        item
        for item in task_distribution["scopes"]
        if item["scope"]["type"] == "worker_relation"
    ]
    assert len(worker_scopes) == 2
    assert {item["scope"]["relation"] for item in worker_scopes} == {"events"}

    scope_types = {item["scope"]["type"] for item in task_distribution["scopes"]}
    assert {"region", "worker", "stage", "relation", "shard"} <= scope_types

    scope_rollups = task_distribution["scope_rollups"]
    worker_rollup = scope_rollups["workers"]
    assert worker_rollup["entity_count"] == 2
    assert worker_rollup["dimensions"]["input_rows"]["p50"] == 200
    assert worker_rollup["dimensions"]["input_rows"]["maximum"] == 300
    assert scope_rollups["regions"]["entity_count"] == 1
    assert scope_rollups["stages"]["entity_count"] == 1
    assert scope_rollups["relations"]["entity_count"] == 1
    assert scope_rollups["shards"]["entity_count"] == 2
    shard = next(
        item
        for item in scope_rollups["shards"]["entities"]
        if item["shard_id"] == "103"
    )
    assert shard["physical_relation"] == "events_103"
    assert shard["shard_identity_kind"] == "task_and_physical_relation"
    assert shard["input_rows"] == 300


def test_distribution_records_zero_baseline_and_quantile_contract() -> None:
    summary = distribution([0, 0, 4], "input_rows")

    assert summary["sample_size"] == 3
    assert summary["quantile_convention"] == "linear_interpolation_h=(n-1)*q"
    assert summary["p50"] == 0
    assert summary["max_to_p50"] is None
    assert summary["max_to_p50_status"] == "undefined_zero_baseline"


def test_scope_rollup_distinguishes_balanced_and_concentrated_hot_shards() -> None:
    balanced = build_trace_document(trace_bundle(task_rows=(200, 200)))[
        "diagnostic_metrics"
    ]["task_distribution"]["scope_rollups"]["workers"]["dimensions"][
        "input_rows"
    ]
    concentrated = build_trace_document(trace_bundle(task_rows=(0, 400)))[
        "diagnostic_metrics"
    ]["task_distribution"]["scope_rollups"]["workers"]["dimensions"][
        "input_rows"
    ]

    assert balanced["cv"] == 0
    assert concentrated["cv"] == 1
    assert concentrated["hottest_entity_id"] == "worker:eu:eu-worker-2"


def test_multi_relation_plan_attributes_scan_inputs_without_fake_cost_split() -> None:
    bundle = trace_bundle(task_rows=(100, 300))
    first_root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
    first_root["Plans"].append(
        {
            "Node Type": "Seq Scan",
            "Relation Name": "users_202",
            "Actual Rows": 40,
            "Actual Loops": 1,
            "Actual Total Time": 2,
            "Temp Written Blocks": 0,
        }
    )

    task_distribution = build_trace_document(bundle)["diagnostic_metrics"][
        "task_distribution"
    ]
    rollups = task_distribution["scope_rollups"]

    relations = {item["relation"]: item for item in rollups["relations"]["entities"]}
    assert relations["events"]["input_rows"] == 400
    assert relations["users"]["input_rows"] == 40
    assert relations["users"]["output_rows"] is None
    assert relations["users"]["duration_ms"] is None
    assert relations["users"]["transferred_bytes"] is None
    assert rollups["shards"]["entity_count"] == 3
    assert sum(item["input_rows"] for item in rollups["shards"]["entities"]) == 440
    assert rollups["regions"]["entities"][0]["input_rows"] == 440

    users_scope = next(
        item
        for item in task_distribution["scopes"]
        if item["scope"].get("type") == "relation"
        and item["scope"].get("relation") == "users"
    )
    assert users_scope["entity_kind"] == "base_relation_scan"
    assert users_scope["dimensions"]["input_rows"]["sum"] == 40
    assert users_scope["dimensions"]["duration_ms"]["availability"] == "missing"


def test_stage_rollup_identity_is_stable_across_runtime_instances() -> None:
    before = trace_bundle(task_rows=(100, 300))
    after = trace_bundle(task_rows=(100, 300))
    after["regional_plans"][0]["global_pid"] = "2002"
    for plan in after["worker_actual_plans"]:
        plan["global_pid"] = "2002"

    before_stage = build_trace_document(before)["diagnostic_metrics"][
        "task_distribution"
    ]["scope_rollups"]["stages"]["entities"][0]
    after_stage = build_trace_document(after)["diagnostic_metrics"][
        "task_distribution"
    ]["scope_rollups"]["stages"]["entities"][0]

    assert before_stage["entity_id"] == after_stage["entity_id"]
    assert before_stage["stage_id"] == after_stage["stage_id"]
    assert before_stage["stage_instance_ids"] != after_stage["stage_instance_ids"]


def test_repartition_stage_statements_are_measured_without_fake_task_ids() -> None:
    graph = {
        "nodes": [
            {"id": "stage", "kind": "regional_operator", "attributes": {}},
            {
                "id": "execution",
                "kind": "worker_execution",
                "attributes": {"duration_ms": 10, "region": "eu", "worker_host": "worker-1"},
            },
            {
                "id": "root",
                "kind": "worker_operator",
                "attributes": {
                    "properties": {
                        "Node Type": "Aggregate",
                        "Actual Rows": 1,
                        "Actual Loops": 1,
                        "Plan Rows": 1,
                    }
                },
            },
            {
                "id": "scan",
                "kind": "worker_operator",
                "attributes": {
                    "properties": {
                        "Node Type": "Seq Scan",
                        "Actual Rows": 100,
                        "Actual Loops": 1,
                        "Plan Rows": 100,
                    }
                },
            },
        ],
        "edges": [
            {
                "id": "stage-execution",
                "source": "stage",
                "target": "execution",
                "relation": "repartition_stage_worker_execution",
            },
            {
                "id": "execution-plan",
                "source": "execution",
                "target": "root",
                "relation": "actual_worker_plan",
            },
            {
                "id": "root-scan",
                "source": "root",
                "target": "scan",
                "relation": "plan_child",
                "attributes": {"child_index": 0},
            },
        ],
    }
    temporal = {
        "wall_clock_intervals": [
            {
                "kind": "citus_repartition_stage_execution",
                "execution_node_id": "execution",
                "started_at_unix": 1.0,
                "finished_at_unix": 1.01,
            }
        ]
    }

    task_distribution = build_diagnostic_metrics(graph, temporal)["task_distribution"]

    assert task_distribution["execution_count"] == 1
    assert task_distribution["task_count"] == 0
    assert task_distribution["repartition_statement_count"] == 1
    assert task_distribution["executions"][0]["task_node_id"] is None
    assert task_distribution["groups"][0]["measured_execution_interval_count"] == 1


def test_spill_intensity_uses_statement_roots_and_captured_block_size() -> None:
    bundle = trace_bundle(task_rows=(100, 100))
    bundle["instrumentation"]["postgres_block_size_bytes"] = 8192
    root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
    root["Temp Written Blocks"] = 2

    spill = build_trace_document(bundle)["diagnostic_metrics"]["spill_intensity"]
    statement = next(item for item in spill["statements"] if item["spill_observed"])

    assert statement["temp_bytes"] == 16384
    assert statement["temp_bytes_per_processed_row"] == 16384 / 101
    assert spill["spill_related_time_over_query_runtime"]["availability"] == "unsupported"
    assert (
        spill["max_spilling_statement_inclusive_time_over_query_runtime_proxy"]["measurement_kind"]
        == "proxy"
    )


def test_data_volume_keeps_scan_pages_and_task_payload_separate() -> None:
    bundle = trace_bundle(task_rows=(100, 100))
    bundle["instrumentation"]["postgres_block_size_bytes"] = 8192
    scan = bundle["worker_actual_plans"][0]["plan"]["Plan"]["Plans"][0]
    scan["Plan Width"] = 0
    scan["Actual Loops"] = 1
    scan["Shared Hit Blocks"] = 10
    scan["Shared Read Blocks"] = 2

    volume = build_trace_document(bundle)["diagnostic_metrics"]["data_volume"]
    scan_measurement = next(
        item for item in volume["scan_operators"] if item["relation_name"] == "events_102"
    )
    task_payload = next(
        item
        for item in volume["worker_to_region_payloads"]
        if item["worker_host"] == "eu-worker-1"
    )

    assert scan_measurement["scan_tuple_emissions"] == 100
    assert "planned_projected_width_bytes" not in scan_measurement
    assert "logical_tuple_payload_proxy_bytes" not in scan_measurement
    assert scan_measurement["operator_output_bytes"]["availability"] == "unsupported"
    assert scan_measurement["shared_touched_blocks"] == 12
    assert scan_measurement["shared_touched_bytes"] == 12 * 8192
    assert task_payload["payload_bytes"] == 800
    assert task_payload["measurement_kind"] == "observed"


def test_concurrency_summary_exposes_qevis_style_gap_and_long_tail() -> None:
    intervals = [
        {"interval_id": "task-1", "started_at_unix": 0.0, "finished_at_unix": 1.0},
        {"interval_id": "task-2", "started_at_unix": 0.0, "finished_at_unix": 0.5},
    ]

    summary = concurrency_summary(intervals)

    assert summary["parallelism_gap"] == 0.25
    assert summary["straggler_ratio"] == 4 / 3
    assert summary["slowest_interval_share_of_envelope"] == 1.0


def test_critical_path_uses_regional_execution_identity_before_region_label() -> None:
    intervals = [
        {
            "interval_id": "gac",
            "kind": "gac_query",
            "started_at_unix": 0.0,
            "finished_at_unix": 10.0,
        },
        {
            "interval_id": "selected-region",
            "kind": "regional_execution",
            "region": "eu",
            "execution_node_id": "region-new",
            "started_at_unix": 1.0,
            "finished_at_unix": 9.0,
        },
        {
            "interval_id": "selected-task",
            "kind": "citus_task_execution",
            "region": "eu",
            "regional_execution_node_id": "region-new",
            "task_node_id": "task-new",
            "started_at_unix": 2.0,
            "finished_at_unix": 8.0,
        },
        {
            "interval_id": "foreign-task-in-same-region",
            "kind": "citus_task_execution",
            "region": "eu",
            "regional_execution_node_id": "region-old",
            "task_node_id": "task-old",
            "started_at_unix": 0.0,
            "finished_at_unix": 8.5,
        },
    ]

    critical = build_interval_critical_path(intervals, {"coverage": {}})

    assert critical["selected_task_interval_id"] == "selected-task"
    assert critical["path_task_node_ids"] == ["task-new"]


def test_prepare_rebuilds_missing_diagnostic_metrics() -> None:
    document = build_trace_document(trace_bundle())
    document.pop("diagnostic_metrics")

    prepared = prepare_trace_document(document)

    assert prepared["diagnostic_metrics"]["schema_version"] == ("citracer-diagnostic-metrics-v1")
    assert prepared["canonical_snapshot"]["metrics"]["diagnostic_metrics_ref"] == (
        "diagnostic_metrics"
    )
