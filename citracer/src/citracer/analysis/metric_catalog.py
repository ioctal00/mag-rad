from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

METRIC_CATALOG_VERSION = "citracer-metric-catalog-v10"


@dataclass(frozen=True)
class DomainSpec:
    domain_id: str
    label: str


@dataclass(frozen=True)
class MetricSpec:
    metric_id: str
    domain_id: str
    label: str
    unit: str
    diff_views: tuple[str, ...] = ()
    formula: str | None = None
    evidence_kind: str = "derived"
    measurement_kind: str = "derived"
    attribution: str = "query_associated"
    regime_role: str = "context_only"


@dataclass(frozen=True)
class PlanPropertySpec:
    property_name: str
    diff_view: str
    include_in_coverage: bool = True


DOMAINS = (
    DomainSpec("remote_fdw_path", "Remote FDW path"),
    DomainSpec("regional_reduction", "Regional reduction"),
    DomainSpec("gac_finalization", "GAC finalization"),
    DomainSpec("imbalance", "Imbalance"),
    DomainSpec("disk_spill", "Disk spill"),
    DomainSpec("repartition_locality", "Repartitioning and locality"),
)

METRICS = (
    MetricSpec(
        "fdw_dispatch_count",
        "remote_fdw_path",
        "FDW dispatches",
        "count",
        regime_role="context_only",
    ),
    MetricSpec(
        "regional_execution_count",
        "remote_fdw_path",
        "Regional executions",
        "count",
        regime_role="context_only",
    ),
    MetricSpec(
        "region_to_gac_rows",
        "remote_fdw_path",
        "Rows received by GAC foreign scans",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "region_to_gac_payload_bytes",
        "remote_fdw_path",
        "Payload transferred from regions to GAC",
        "bytes",
        ("data_flow",),
        evidence_kind="observed",
        measurement_kind="observed",
    ),
    MetricSpec(
        "fdw_inclusive_time_sum_over_root",
        "remote_fdw_path",
        "Summed FDW inclusive time over GAC root time",
        "ratio",
        regime_role="eligible",
    ),
    MetricSpec(
        "fdw_longest_branch_time_over_root",
        "remote_fdw_path",
        "Longest FDW branch time over GAC root time",
        "ratio",
        regime_role="eligible",
    ),
    MetricSpec(
        "fdw_observed_interval_union_over_root",
        "remote_fdw_path",
        "Aligned regional interval union over GAC root time",
        "ratio",
        regime_role="eligible",
    ),
    MetricSpec(
        "fdw_observed_overlap",
        "remote_fdw_path",
        "Aligned wall time with at least two active regional branches",
        "milliseconds",
    ),
    MetricSpec(
        "worker_to_region_task_payload_bytes",
        "regional_reduction",
        "Worker task payload returned to regional coordinators",
        "bytes",
        ("data_flow",),
        "sum(parsed task tuple-data byte counts)",
    ),
    MetricSpec(
        "regional_input_rows",
        "regional_reduction",
        "Base-relation rows read below regional tasks",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "regional_output_rows",
        "regional_reduction",
        "Regional output rows",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "regional_input_to_output_rows_ratio",
        "regional_reduction",
        "Regional input-to-output row ratio",
        "base_relation_rows_per_regional_output_row",
        ("data_flow",),
        "sum(base-relation scan effective rows) / sum(regional root effective rows)",
        regime_role="eligible",
    ),
    MetricSpec(
        "drf_rows",
        "regional_reduction",
        "Aggregation row reduction factor (DRF)",
        "base_relation_rows_per_regional_output_row",
        ("data_flow",),
        (
            "sum(base-relation scan effective rows) / sum(regional root effective "
            "rows), only for aggregate scope without a join"
        ),
        regime_role="eligible",
    ),
    MetricSpec(
        "join_output_rows",
        "regional_reduction",
        "Rows emitted by target-side join roots",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "regional_aggregate_observed",
        "regional_reduction",
        "Regional aggregate observed",
        "boolean",
    ),
    MetricSpec(
        "gac_final_rows",
        "gac_finalization",
        "GAC final rows",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "gac_fanin_rows",
        "gac_finalization",
        "GAC fan-in rows",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "gac_fanin_to_final_rows_ratio",
        "gac_finalization",
        "GAC input rows per final row",
        "rows_per_final_row",
        ("data_flow",),
        regime_role="eligible",
    ),
    MetricSpec(
        "gac_candidate_blocking_operator_count",
        "gac_finalization",
        "GAC operators with potentially blocking or materializing behavior",
        "count",
    ),
    MetricSpec(
        "regional_rows_isf_normalized",
        "imbalance",
        "Regional row imbalance (ISF)",
        "normalized_ratio",
        ("placement",),
        "(max/mean - 1) / (N - 1)",
        regime_role="eligible",
    ),
    MetricSpec(
        "regional_time_cv",
        "imbalance",
        "Regional time variation (CV)",
        "coefficient_of_variation",
        regime_role="eligible",
    ),
    MetricSpec(
        "task_scan_rows_isf_normalized",
        "imbalance",
        "Task scan-row imbalance (ISF)",
        "normalized_ratio",
        ("placement",),
        "(max/mean - 1) / (N - 1)",
        regime_role="eligible",
    ),
    MetricSpec(
        "task_scan_rows_cv",
        "imbalance",
        "Task scan-row variation (CV)",
        "coefficient_of_variation",
        regime_role="eligible",
    ),
    MetricSpec(
        "task_plan_coverage_ratio",
        "imbalance",
        "Matched task plans over expected tasks",
        "ratio",
        formula="matched task plans / expected Citus tasks",
        regime_role="quality_gate",
    ),
    MetricSpec(
        "spill_operator_count",
        "disk_spill",
        "Operators carrying spill evidence",
        "count",
        ("resources",),
    ),
    MetricSpec(
        "statement_temp_written_blocks_max",
        "disk_spill",
        "Maximum temporary blocks written by one statement root",
        "blocks",
        ("resources",),
    ),
    MetricSpec(
        "statement_temp_read_blocks_max",
        "disk_spill",
        "Maximum temporary blocks read by one statement root",
        "blocks",
        ("resources",),
    ),
    MetricSpec(
        "statement_spill_count",
        "disk_spill",
        "Statement roots with temporary block activity",
        "count",
        ("resources",),
    ),
    MetricSpec(
        "max_operator_temp_written_blocks",
        "disk_spill",
        "Maximum temporary blocks reported by one operator",
        "blocks",
        ("resources",),
    ),
    MetricSpec(
        "external_sort_operator_count",
        "disk_spill",
        "Operators using an external sort method",
        "count",
        ("resources",),
    ),
    MetricSpec(
        "multi_batch_hash_operator_count",
        "disk_spill",
        "Hash operators using more than one batch",
        "count",
        ("resources",),
    ),
    MetricSpec(
        "citus_task_count",
        "repartition_locality",
        "Citus tasks",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "repartition_marker_count",
        "repartition_locality",
        "Repartition markers",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "repartition_stage_count",
        "repartition_locality",
        "Observed repartition stages",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "producer_statement_count",
        "repartition_locality",
        "Observed partition-producing statements",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "logical_fragment_count",
        "repartition_locality",
        "Unique source-to-target fragments",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "potential_fragment_slot_count",
        "repartition_locality",
        "Planner-level potential source-to-target fragment slots",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "fetch_call_count",
        "repartition_locality",
        "Observed fetch_intermediate_results calls",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "fragment_copy_attempt_count",
        "repartition_locality",
        "Result-ID bindings copied by observed fetch calls",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "unique_fragment_copy_count",
        "repartition_locality",
        "Unique result-ID and target copy bindings",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "retry_fragment_copy_count",
        "repartition_locality",
        "Repeated copies of the same result ID to one target",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "remote_transfer_count",
        "repartition_locality",
        "Transfers between different workers",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "local_transfer_count",
        "repartition_locality",
        "Transfers retained on one worker",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "remote_fragment_fraction",
        "repartition_locality",
        "Fraction of classified fragments crossing an execution-node boundary",
        "ratio",
        ("data_flow",),
        "unique remote logical fragments / unique classified logical fragments",
        regime_role="eligible",
    ),
    MetricSpec(
        "target_partition_count",
        "repartition_locality",
        "Observed target partitions",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "target_fanin_isf",
        "repartition_locality",
        "Target partition fan-in imbalance",
        "normalized_ratio",
        ("data_flow",),
        "normalized ISF over logical fragment counts per target partition",
        regime_role="eligible",
    ),
    MetricSpec(
        "fragment_size_cv",
        "repartition_locality",
        "Fragment-size variation",
        "coefficient_of_variation",
        ("data_flow",),
        regime_role="eligible",
    ),
    MetricSpec(
        "consumer_function_scan_count",
        "repartition_locality",
        "Function Scan operators reading intermediate results",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "consumer_call_count",
        "repartition_locality",
        "Observed read_intermediate_results calls",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "consumer_result_binding_count",
        "repartition_locality",
        "Result-ID bindings passed to consumer calls",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "unique_consumed_fragment_count",
        "repartition_locality",
        "Unique result IDs consumed by target-side reads",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "orphan_fragment_count",
        "repartition_locality",
        "Produced fragments without a linked consumer",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "unresolved_fetch_count",
        "repartition_locality",
        "Fetches without complete fragment and endpoint identity",
        "count",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "intermediate_lifetime",
        "repartition_locality",
        "Maximum observed intermediate-result lifetime",
        "milliseconds",
        ("data_flow",),
        "producer completion to last linked consumer completion",
    ),
    MetricSpec(
        "repartition_transfer_bytes",
        "repartition_locality",
        "Directly observed worker-to-worker repartition transfer",
        "bytes",
        ("data_flow",),
    ),
    MetricSpec(
        "intermediate_materialized_bytes",
        "repartition_locality",
        "Citus intermediate data materialized by retained stages",
        "bytes",
        ("data_flow",),
        regime_role="context_only",
    ),
    MetricSpec(
        "intermediate_materialized_bytes_per_source_row",
        "repartition_locality",
        "Materialized intermediate bytes per source row",
        "bytes_per_row",
        ("data_flow",),
        "intermediate materialized bytes / (repartition source rows + 1)",
        regime_role="eligible",
    ),
    MetricSpec(
        "consumer_temp_blocks_per_input_row",
        "repartition_locality",
        "Consumer temporary blocks per exchanged input row",
        "blocks_per_row",
        ("resources",),
        "consumer statement-root temp written blocks / (consumer input rows + 1)",
        regime_role="eligible",
    ),
    MetricSpec(
        "side_a_scan_rows",
        "regional_reduction",
        "Base-relation rows read on join side A (outer)",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "side_b_scan_rows",
        "regional_reduction",
        "Base-relation rows read on join side B (inner)",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "side_a_partitioned_rows",
        "repartition_locality",
        "Exchanged partition rows consumed on join side A",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "side_b_partitioned_rows",
        "repartition_locality",
        "Exchanged partition rows consumed on join side B",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "target_partition_input_rows",
        "repartition_locality",
        "Total exchanged partition rows consumed by target joins",
        "rows",
        ("data_flow",),
    ),
    MetricSpec(
        "repartition_map_task_count_sum",
        "repartition_locality",
        "Repartition map tasks",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "repartition_merge_task_count_sum",
        "repartition_locality",
        "Repartition merge tasks",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "repartition_final_task_count_sum",
        "repartition_locality",
        "Repartition final-stage tasks",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
    MetricSpec(
        "distinct_worker_endpoint_count",
        "repartition_locality",
        "Distinct worker endpoints",
        "count",
        ("placement",),
        regime_role="context_only",
    ),
)

PLAN_PROPERTIES = (
    PlanPropertySpec("Actual Rows", "data_flow"),
    PlanPropertySpec("Actual Loops", "data_flow", False),
    PlanPropertySpec("Actual Startup Time", "outcome_context"),
    PlanPropertySpec("Actual Total Time", "outcome_context"),
    PlanPropertySpec("Plan Rows", "data_flow", False),
    PlanPropertySpec("Shared Hit Blocks", "resources"),
    PlanPropertySpec("Shared Read Blocks", "resources"),
    PlanPropertySpec("Shared Written Blocks", "resources", False),
    PlanPropertySpec("Local Hit Blocks", "resources"),
    PlanPropertySpec("Local Read Blocks", "resources"),
    PlanPropertySpec("Local Written Blocks", "resources", False),
    PlanPropertySpec("Temp Read Blocks", "resources"),
    PlanPropertySpec("Temp Written Blocks", "resources"),
    PlanPropertySpec("I/O Read Time", "resources"),
    PlanPropertySpec("I/O Write Time", "resources"),
    PlanPropertySpec("Shared I/O Read Time", "resources"),
    PlanPropertySpec("Shared I/O Write Time", "resources"),
    PlanPropertySpec("Local I/O Read Time", "resources"),
    PlanPropertySpec("Local I/O Write Time", "resources"),
    PlanPropertySpec("Temp I/O Read Time", "resources"),
    PlanPropertySpec("Temp I/O Write Time", "resources"),
    PlanPropertySpec("Peak Memory Usage", "resources"),
    PlanPropertySpec("Original Hash Buckets", "resources", False),
    PlanPropertySpec("Hash Buckets", "resources"),
    PlanPropertySpec("Original Hash Batches", "resources", False),
    PlanPropertySpec("Hash Batches", "resources"),
    PlanPropertySpec("HashAgg Batches", "resources"),
    PlanPropertySpec("Disk Usage", "resources"),
    PlanPropertySpec("Storage", "resources", False),
    PlanPropertySpec("Maximum Storage", "resources"),
    PlanPropertySpec("Cache Hits", "resources"),
    PlanPropertySpec("Cache Misses", "resources"),
    PlanPropertySpec("Cache Evictions", "resources"),
    PlanPropertySpec("Cache Overflows", "resources"),
    PlanPropertySpec("Cache Mode", "resources", False),
    PlanPropertySpec("Sort Space Type", "resources", False),
    PlanPropertySpec("Sort Space Used", "resources"),
    PlanPropertySpec("Rows Removed by Filter", "data_flow", False),
    PlanPropertySpec("Rows Removed by Join Filter", "data_flow", False),
    PlanPropertySpec("Rows Removed by Index Recheck", "data_flow", False),
    PlanPropertySpec("Workers Planned", "placement", False),
    PlanPropertySpec("Workers Launched", "placement", False),
)

DOMAIN_BY_ID = {item.domain_id: item for item in DOMAINS}
METRIC_BY_ID = {item.metric_id: item for item in METRICS}
PLAN_PROPERTY_BY_NAME = {item.property_name: item for item in PLAN_PROPERTIES}

DOMAIN_METRIC_SCOPE = {
    "remote_fdw_path": "gac_region_boundary",
    "regional_reduction": "regional_and_worker_execution",
    "gac_finalization": "gac_execution",
    "imbalance": "regional_or_worker_distribution",
    "disk_spill": "linked_plan_operators",
    "repartition_locality": "citus_execution",
}

DOMAIN_METRIC_SOURCE = {
    "remote_fdw_path": "linked_gac_fdw_regional_and_task_evidence",
    "regional_reduction": "linked_regional_and_worker_plan_evidence",
    "gac_finalization": "gac_actual_plan_evidence",
    "imbalance": "linked_regional_and_worker_plan_evidence",
    "disk_spill": "linked_actual_plan_operator_evidence",
    "repartition_locality": "linked_citus_plan_and_task_evidence",
}


def metric(metric_id: str) -> MetricSpec:
    try:
        return METRIC_BY_ID[metric_id]
    except KeyError as exc:
        raise KeyError(f"unknown metric: {metric_id}") from exc


def metric_scope(metric_id: str) -> str:
    return DOMAIN_METRIC_SCOPE[metric(metric_id).domain_id]


def metric_source(metric_id: str) -> str:
    return DOMAIN_METRIC_SOURCE[metric(metric_id).domain_id]


def domain_label(domain_id: str) -> str:
    try:
        return DOMAIN_BY_ID[domain_id].label
    except KeyError as exc:
        raise KeyError(f"unknown domain: {domain_id}") from exc


def metric_label(metric_id: str) -> str:
    return metric(metric_id).label


def metric_ids_for_view(view: str) -> set[str]:
    return {item.metric_id for item in METRICS if view in item.diff_views}


def metric_ids_for_regime_vector() -> set[str]:
    return {item.metric_id for item in METRICS if item.regime_role == "eligible"}


def metric_regime_role(metric_id: str) -> str:
    return metric(metric_id).regime_role


def coverage_plan_properties() -> tuple[str, ...]:
    return tuple(
        item.property_name for item in PLAN_PROPERTIES if item.include_in_coverage
    )


def comparison_plan_properties() -> tuple[str, ...]:
    return tuple(item.property_name for item in PLAN_PROPERTIES)


def plan_property_names_for_view(view: str) -> set[str]:
    return {
        item.property_name for item in PLAN_PROPERTIES if item.diff_view == view
    }


def metric_catalog_document() -> dict[str, Any]:
    return {
        "schema_version": METRIC_CATALOG_VERSION,
        "domains": [
            {
                **asdict(domain),
                "metrics": [
                    asdict(item)
                    for item in METRICS
                    if item.domain_id == domain.domain_id
                ],
            }
            for domain in DOMAINS
        ],
        "plan_properties": [asdict(item) for item in PLAN_PROPERTIES],
    }
