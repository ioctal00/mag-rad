from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.coordinator_accounting import build_coordinator_ledger
from citracer.analysis.diagnostic_metrics import build_diagnostic_metrics, distribution
from citracer.analysis.local_processing import build_local_processing_ledger
from citracer.analysis.measurement_contract import with_measurement_definition
from citracer.analysis.metric_catalog import METRIC_BY_ID
from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SEMANTICS
from citracer.core.model import TraceContractError, digest, finalize_canonical_id, json_value

EXECUTION_ACCOUNT_SCHEMA = "citracer-execution-account"


DATAFLOW_METRICS = (
    "region_to_gac_rows",
    "region_to_gac_payload_bytes",
    "worker_to_region_task_payload_bytes",
    "regional_input_rows",
    "regional_output_rows",
    "join_output_rows",
    "gac_fanin_rows",
    "gac_final_rows",
    "side_a_scan_rows",
    "side_b_scan_rows",
    "side_a_partitioned_rows",
    "side_b_partitioned_rows",
    "target_partition_input_rows",
    "repartition_transfer_bytes",
)

MATERIALIZATION_METRICS = (
    "statement_temp_written_blocks_max",
    "statement_temp_read_blocks_max",
    "statement_spill_count",
    "spill_operator_count",
    "max_operator_temp_written_blocks",
    "external_sort_operator_count",
    "multi_batch_hash_operator_count",
    "intermediate_materialized_bytes",
    "intermediate_materialized_bytes_per_source_row",
    "consumer_temp_blocks_per_input_row",
)

DISTRIBUTION_METRICS = (
    "regional_rows_isf_normalized",
    "regional_time_cv",
    "task_scan_rows_isf_normalized",
    "task_scan_rows_cv",
    "task_plan_coverage_ratio",
    "remote_fragment_fraction",
    "target_fanin_isf",
    "fragment_size_cv",
)

STRUCTURE_METRICS = (
    "fdw_dispatch_count",
    "regional_execution_count",
    "citus_task_count",
    "distinct_worker_endpoint_count",
    "repartition_marker_count",
    "repartition_stage_count",
    "producer_statement_count",
    "logical_fragment_count",
    "potential_fragment_slot_count",
    "fetch_call_count",
    "fragment_copy_attempt_count",
    "unique_fragment_copy_count",
    "retry_fragment_copy_count",
    "remote_transfer_count",
    "local_transfer_count",
    "target_partition_count",
    "consumer_function_scan_count",
    "consumer_call_count",
    "consumer_result_binding_count",
    "unique_consumed_fragment_count",
    "orphan_fragment_count",
    "unresolved_fetch_count",
)


def build_execution_account(
    document: Mapping[str, Any], *, trace_ref: str | None = None
) -> dict[str, Any]:
    """Extract a compact, non-causal post-execution account from one trace."""
    snapshot = mapping(document.get("canonical_snapshot"))
    if not snapshot:
        raise TraceContractError("trace document lacks canonical_snapshot")

    metric_index = index_metrics(snapshot)
    temporal = mapping(document.get("temporal_execution_view"))
    diagnostic = current_diagnostic_metrics(document, temporal)
    typed_boundaries = build_typed_boundary_ledger(document)
    identity = mapping(snapshot.get("identity"))
    trace_token = identity.get("trace_token") or document.get("trace_token")

    account_metric_ids = (
        DATAFLOW_METRICS
        + MATERIALIZATION_METRICS
        + DISTRIBUTION_METRICS
        + STRUCTURE_METRICS
    )
    dataflow_ledger = metric_ledger(
        metric_index,
        DATAFLOW_METRICS,
        aggregation="sum_only_over_nonduplicated_typed_boundaries",
    )
    dataflow_ledger["values_role"] = "metric_catalog_cross_check_and_compact_lookup"
    dataflow_ledger["typed_boundaries"] = typed_boundaries
    dataflow_ledger["reconciliation"] = reconcile_boundary_metrics(
        metric_index, typed_boundaries
    )
    account = {
        "schema": EXECUTION_ACCOUNT_SCHEMA,
        "contract_status": "evolving",
        "trace": {
            "trace_token": trace_token,
            "trace_ref": trace_ref,
            "snapshot_id": snapshot.get("snapshot_id"),
            "query": json_value(mapping(identity.get("query"))),
        },
        "morphology": build_morphology(metric_index, temporal),
        "ledgers": {
            "wall_clock": build_wall_clock_ledger(snapshot, temporal),
            "elapsed_occupancy": build_elapsed_occupancy_ledger(temporal),
            "dataflow": dataflow_ledger,
            "coordinators": build_coordinator_ledger(document, typed_boundaries),
            "local_processing": build_local_processing_ledger(document),
            "materialization": metric_ledger(
                metric_index,
                MATERIALIZATION_METRICS,
                aggregation="statement_root_boundaries_and_operator_local_evidence",
            ),
            "distribution": build_distribution_ledger(
                metric_index, temporal, diagnostic
            ),
            "structure": metric_ledger(
                metric_index,
                STRUCTURE_METRICS,
                aggregation="canonical_identity_counts",
            ),
        },
        "quality": {
            "trace_status": mapping(snapshot.get("quality")).get("status"),
            "missing_is_zero": False,
            "metric_coverage": summarize_metric_coverage(
                metric_index, account_metric_ids
            ),
            "accounting_policy": (
                "Only dimensionally compatible values are compared or aggregated. "
                "Parallel inclusive times are not converted into one percentage budget."
            ),
        },
    }
    finalize_canonical_id(account, "account_id", "account")
    return account


BOUNDARY_METRIC_RECONCILIATION = (
    ("region_to_gac", "rows", "region_to_gac_rows"),
    ("region_to_gac", "bytes", "region_to_gac_payload_bytes"),
    ("worker_to_region", "bytes", "worker_to_region_task_payload_bytes"),
)


def reconcile_boundary_metrics(
    metric_index: Mapping[str, Mapping[str, Any]],
    boundary_ledger: Mapping[str, Any],
) -> dict[str, Any]:
    """Cross-check edge-derived totals against legacy catalog summaries.

    Typed boundary records remain authoritative. The metric catalog values are
    retained as an independent compact projection and never silently replace a
    missing or mismatched edge-derived value.
    """
    rollups = mapping(boundary_ledger.get("rollups"))
    checks = []
    for boundary_kind, dimension, metric_id in BOUNDARY_METRIC_RECONCILIATION:
        typed = mapping(
            mapping(mapping(rollups.get(boundary_kind)).get("dimensions")).get(
                dimension
            )
        )
        metric = metric_index.get(metric_id)
        legacy = compact_metric(metric_id, metric) if metric and metric_is_usable(metric) else {}
        typed_value = finite_number(typed.get("value"))
        legacy_value = finite_number(legacy.get("value"))
        typed_unit = typed.get("unit")
        legacy_unit = legacy.get("unit")
        comparison_value = typed_value
        comparison_unit = typed_unit
        comparison_scope = boundary_kind
        additional_typed_scope = None
        if metric_id == "worker_to_region_task_payload_bytes":
            local = mapping(
                mapping(mapping(rollups.get("coordinator_local_task")).get("dimensions")).get(
                    dimension
                )
            )
            local_value = finite_number(local.get("value"))
            if local_value is not None:
                comparison_value = (typed_value or 0.0) + local_value
                comparison_unit = typed_unit or local.get("unit")
                comparison_scope = "all_citus_task_results"
                additional_typed_scope = {
                    "boundary_kind": "coordinator_local_task",
                    "measurement": json_value(local),
                }

        if comparison_value is None and legacy_value is None:
            status = "not_observed"
        elif comparison_value is None:
            status = "legacy_only"
        elif legacy_value is None:
            status = "typed_boundary_only"
        elif comparison_unit != legacy_unit:
            status = "unit_mismatch"
        elif measurements_equal(comparison_value, legacy_value):
            status = (
                "reconciled_with_coordinator_local_tasks"
                if additional_typed_scope
                else "reconciled"
            )
        else:
            status = "mismatch"

        checks.append(
            {
                "boundary_kind": boundary_kind,
                "dimension": dimension,
                "metric_id": metric_id,
                "status": status,
                "typed_boundary": json_value(typed) if typed else None,
                "comparison_scope": comparison_scope,
                "typed_comparison_value": comparison_value,
                "additional_typed_scope": additional_typed_scope,
                "metric_catalog": json_value(legacy) if legacy else None,
                "absolute_delta": (
                    legacy_value - comparison_value
                    if comparison_value is not None
                    and legacy_value is not None
                    and comparison_unit == legacy_unit
                    else None
                ),
            }
        )

    mismatches = [
        item
        for item in checks
        if item["status"] in {"mismatch", "unit_mismatch", "legacy_only"}
    ]
    return {
        "authority": "typed_boundary_records",
        "checks": checks,
        "status": "mismatch" if mismatches else "consistent",
        "mismatch_count": len(mismatches),
        "semantics": (
            "Legacy global metrics are cross-checks only. A discrepancy is "
            "reported and never resolved by silently replacing canonical edge data."
        ),
    }


def measurements_equal(left: float, right: float) -> bool:
    tolerance = max(abs(left), abs(right), 1.0) * 1e-9
    return abs(left - right) <= tolerance


def build_wall_clock_ledger(
    snapshot: Mapping[str, Any], temporal: Mapping[str, Any]
) -> dict[str, Any]:
    scopes: dict[str, Any] = {}
    for scope, summary in sorted(mapping(temporal.get("concurrency")).items()):
        if not isinstance(summary, Mapping):
            continue
        values = {}
        for source_name, output_name in (
            ("busy_span_ms", "occupied_span_ms"),
            ("envelope_span_ms", "envelope_span_ms"),
            ("overlapped_busy_ms", "overlapped_occupied_span_ms"),
        ):
            value = finite_number(summary.get(source_name))
            if value is not None:
                values[output_name] = derived_value(
                    value,
                    "milliseconds",
                    metric_definition_id=f"wall_clock.{output_name}.v1",
                    scope_semantics=f"temporal_scope:{scope}",
                    aggregation_law="interval_union",
                )
        if values:
            scopes[str(scope)] = values

    result = {
        "aggregation": "interval_union_by_scope",
        "scopes": scopes,
    }
    end_to_end = end_to_end_duration_ms(snapshot)
    if end_to_end is not None:
        result["end_to_end_ms"] = observed_value(
            end_to_end,
            "milliseconds",
            source="canonical_snapshot.results.outcomes",
            metric_definition_id="trace.end_to_end_elapsed.v1",
            scope_semantics="query_execution",
            aggregation_law="nonadditive",
        )
    return result


def build_elapsed_occupancy_ledger(temporal: Mapping[str, Any]) -> dict[str, Any]:
    scopes: dict[str, Any] = {}
    for scope, summary in sorted(mapping(temporal.get("concurrency")).items()):
        if not isinstance(summary, Mapping):
            continue
        work = finite_number(summary.get("work_ms"))
        occupied = finite_number(summary.get("busy_span_ms"))
        if work is None:
            continue
        entry: dict[str, Any] = {
            "summed_statement_elapsed_ms": derived_value(
                work,
                "milliseconds",
                metric_definition_id="elapsed_occupancy.summed_statement_elapsed.v1",
                scope_semantics=f"temporal_scope:{scope}",
                aggregation_law="additive_across_deduplicated_statement_intervals",
            )
        }
        if occupied is not None and occupied > 0:
            entry["average_live_statement_concurrency"] = derived_value(
                work / occupied,
                "ratio",
                metric_definition_id=(
                    "elapsed_occupancy.average_live_statement_concurrency.v1"
                ),
                scope_semantics=f"temporal_scope:{scope}",
                aggregation_law="nonadditive_ratio",
            )
        maximum = finite_number(summary.get("max_observed_concurrency"))
        if maximum is not None:
            entry["peak_overlapping_statements"] = derived_value(
                maximum,
                "count",
                metric_definition_id=(
                    "elapsed_occupancy.peak_overlapping_statements.v1"
                ),
                scope_semantics=f"temporal_scope:{scope}",
                aggregation_law="maximum",
            )
        scopes[str(scope)] = entry
    return {
        "aggregation": "sum_of_deduplicated_statement_elapsed_intervals_by_scope",
        "scopes": scopes,
        "semantics": (
            "summed_statement_elapsed_ms includes compute and any waits inside each "
            "observed statement interval. It can exceed occupied wall time when "
            "statements overlap and is not query-attributed CPU work."
        ),
    }


def build_distribution_ledger(
    metric_index: Mapping[str, Mapping[str, Any]],
    temporal: Mapping[str, Any],
    diagnostic: Mapping[str, Any],
) -> dict[str, Any]:
    ledger = metric_ledger(
        metric_index,
        DISTRIBUTION_METRICS,
        aggregation="distribution_not_sum",
    )
    scopes: dict[str, Any] = {}
    for scope, summary in sorted(mapping(temporal.get("concurrency")).items()):
        if not isinstance(summary, Mapping):
            continue
        entry = {}
        for source_name, output_name, unit in (
            ("straggler_ratio", "straggler_ratio", "ratio"),
            ("parallelism_gap", "parallelism_gap", "ratio"),
            ("interval_count", "interval_count", "count"),
            ("slowest_interval_share_of_envelope", "slowest_interval_share", "ratio"),
        ):
            value = finite_number(summary.get(source_name))
            if value is not None:
                entry[output_name] = derived_value(
                    value,
                    unit,
                    metric_definition_id=f"distribution.temporal.{output_name}.v1",
                    scope_semantics=f"temporal_scope:{scope}",
                    aggregation_law="distribution_statistic",
                )
        if entry:
            scopes[str(scope)] = entry
    ledger["temporal_scopes"] = scopes
    task_distribution = mapping(diagnostic.get("task_distribution"))
    workload_scopes = task_distribution.get("scopes")
    if isinstance(workload_scopes, list):
        ledger["workload_scopes"] = account_workload_scopes(workload_scopes)
    scope_rollups = task_distribution.get("scope_rollups")
    if isinstance(scope_rollups, Mapping):
        ledger["scope_rollups"] = account_scope_rollups(scope_rollups)
        ledger["comparison_groups"] = account_comparison_groups(scope_rollups)
    ledger["semantics"] = (
        "Shard/task distributions retain region, worker, stage, relation, and "
        "physical shard scope. Scope rollups compare accumulated observed execution "
        "elapsed across canonical entities. Duration includes waits inside each "
        "statement interval and is neither CPU work nor occupied wall time."
    )
    return ledger


DISTRIBUTION_UNITS = {
    "input_rows": "rows",
    "output_rows": "rows",
    "duration_ms": "milliseconds",
    "temp_bytes": "bytes",
    "transferred_bytes": "bytes",
}


def account_workload_scopes(scopes: list[Any]) -> dict[str, Any]:
    result = {}
    for item in scopes:
        if not isinstance(item, Mapping) or not item.get("scope_id"):
            continue
        scope_id = str(item["scope_id"])
        result[scope_id] = {
            "scope": json_value(mapping(item.get("scope"))),
            "entity_kind": item.get("entity_kind"),
            "execution_count": item.get("execution_count"),
            "stage_instance_ids": json_value(item.get("stage_instance_ids") or []),
            "dimensions": account_distribution_dimensions(
                mapping(item.get("dimensions"))
            ),
        }
    return result


def account_scope_rollups(rollups: Mapping[str, Any]) -> dict[str, Any]:
    result = {}
    for scope_type in ("regions", "workers", "stages", "relations", "shards"):
        source = mapping(rollups.get(scope_type))
        entities = {}
        for item in source.get("entities", []):
            if not isinstance(item, Mapping) or not item.get("entity_id"):
                continue
            dimensions = {}
            for dimension, unit in DISTRIBUTION_UNITS.items():
                value = finite_number(item.get(dimension))
                if value is not None:
                    dimensions[dimension] = derived_value(
                        value,
                        unit,
                        metric_definition_id=f"distribution.entity.{dimension}.v1",
                        scope_semantics=f"{scope_type}_entity",
                        aggregation_law="entity_total",
                    )
            entities[str(item["entity_id"])] = {
                "identity": json_value(
                    {
                        name: item.get(name)
                        for name in (
                            "region",
                            "worker_host",
                            "stage_id",
                            "stage_role",
                            "stage_identity_kind",
                            "stage_instance_ids",
                            "stage_instance_identity_kinds",
                            "relation",
                            "physical_relation",
                            "shard_id",
                            "task_shard_id",
                            "shard_identity_kind",
                            "worker_hosts",
                        )
                        if item.get(name) is not None
                    }
                ),
                "execution_count": item.get("execution_count"),
                "dimensions": dimensions,
            }
        result[scope_type] = {
            "entity_kind": source.get("entity_kind"),
            "entity_count": source.get("entity_count"),
            "dimensions": account_distribution_dimensions(
                mapping(source.get("dimensions"))
            ),
            "entities": entities,
        }
    result["semantics"] = rollups.get("semantics")
    return result


def account_comparison_groups(rollups: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build only operationally comparable sibling groups for the UI and diff."""
    groups: list[dict[str, Any]] = []

    append_comparison_group(
        groups,
        comparison_id="regions",
        comparison_kind="sibling_regions",
        scope={},
        entities=entity_list(mapping(rollups.get("regions"))),
    )

    workers_by_region: dict[str, list[Mapping[str, Any]]] = {}
    for entity in entity_list(mapping(rollups.get("workers"))):
        region = str(entity.get("region") or "unknown")
        workers_by_region.setdefault(region, []).append(entity)
    for region, entities in sorted(workers_by_region.items()):
        append_comparison_group(
            groups,
            comparison_id=f"workers:{region}",
            comparison_kind="workers_within_region",
            scope={"region": region},
            entities=entities,
        )

    shards_by_relation: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for entity in entity_list(mapping(rollups.get("shards"))):
        region = str(entity.get("region") or "unknown")
        relation = str(entity.get("relation") or "unknown")
        shards_by_relation.setdefault((region, relation), []).append(entity)
    for (region, relation), entities in sorted(shards_by_relation.items()):
        append_comparison_group(
            groups,
            comparison_id=f"shards:{region}:{relation}",
            comparison_kind="shards_within_region_relation",
            scope={"region": region, "relation": relation},
            entities=entities,
        )

    return groups


def append_comparison_group(
    groups: list[dict[str, Any]],
    *,
    comparison_id: str,
    comparison_kind: str,
    scope: Mapping[str, Any],
    entities: list[Mapping[str, Any]],
) -> None:
    if len(entities) < 2:
        return
    dimensions = {
        dimension: distribution(
            [entity.get(dimension) for entity in entities],
            dimension,
            entity_ids=[str(entity.get("entity_id") or "unknown") for entity in entities],
        )
        for dimension in DISTRIBUTION_UNITS
    }
    if mapping(dimensions.get("input_rows")).get("availability") == "missing":
        return
    groups.append(
        {
            "comparison_id": comparison_id,
            "comparison_kind": comparison_kind,
            "scope": json_value(scope),
            "entity_count": len(entities),
            "coverage_status": (
                "partial"
                if any(
                    mapping(value).get("availability") == "partial"
                    for value in dimensions.values()
                )
                else "complete"
            ),
            "dimensions": account_distribution_dimensions(dimensions),
            "entities": account_distribution_entities(entities),
        }
    )


def entity_list(rollup: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [item for item in rollup.get("entities", []) if isinstance(item, Mapping)]


def account_distribution_entities(
    entities: list[Mapping[str, Any]],
) -> dict[str, Any]:
    result = {}
    for item in entities:
        entity_id = str(item.get("entity_id") or "")
        if not entity_id:
            continue
        dimensions = {}
        for dimension, unit in DISTRIBUTION_UNITS.items():
            value = finite_number(item.get(dimension))
            if value is not None:
                dimensions[dimension] = derived_value(
                    value,
                    unit,
                    metric_definition_id=f"distribution.entity.{dimension}.v1",
                    scope_semantics="comparison_group_entity",
                    aggregation_law="entity_total",
                )
        result[entity_id] = {
            "identity": json_value(
                {
                    name: item.get(name)
                    for name in (
                        "region",
                        "worker_host",
                        "relation",
                        "physical_relation",
                        "shard_id",
                    )
                    if item.get(name) is not None
                }
            ),
            "execution_count": item.get("execution_count"),
            "dimensions": dimensions,
        }
    return result


def account_distribution_dimensions(
    dimensions: Mapping[str, Any],
) -> dict[str, Any]:
    result = {}
    for dimension, unit in DISTRIBUTION_UNITS.items():
        summary = mapping(dimensions.get(dimension))
        if not summary or summary.get("availability") == "missing":
            continue
        coverage_status = (
            "partial" if summary.get("availability") == "partial" else "complete"
        )
        values = {}
        for statistic, statistic_unit in (
            ("count", "count"),
            ("sum", unit),
            ("minimum", unit),
            ("p50", unit),
            ("p95", unit),
            ("maximum", unit),
            ("mean", unit),
            ("max_to_p50", "ratio"),
            ("isf", "ratio"),
            ("cv", "coefficient_of_variation"),
            ("gini", "ratio"),
        ):
            value = finite_number(summary.get(statistic))
            if value is not None:
                values[statistic] = typed_derived_value(
                    value,
                    statistic_unit,
                    coverage_status=coverage_status,
                    metric_definition_id=(
                        f"distribution.{dimension}.{statistic}.v1"
                    ),
                    scope_semantics="sibling_entity_distribution",
                )
        result[dimension] = {
            "values": values,
            "hottest_entity_id": summary.get("hottest_entity_id"),
            "sample_size": int(summary.get("sample_size") or summary.get("count") or 0),
            "quantile_convention": summary.get("quantile_convention"),
            "max_to_p50_status": summary.get("max_to_p50_status"),
        }
    return result


def typed_derived_value(
    value: float,
    unit: str,
    *,
    coverage_status: str,
    metric_definition_id: str,
    scope_semantics: str,
) -> dict[str, Any]:
    result = derived_value(
        value,
        unit,
        metric_definition_id=metric_definition_id,
        scope_semantics=scope_semantics,
        aggregation_law="distribution_statistic",
    )
    result["coverage_status"] = coverage_status
    return result


def current_diagnostic_metrics(
    document: Mapping[str, Any], temporal: Mapping[str, Any]
) -> Mapping[str, Any]:
    diagnostic = mapping(document.get("diagnostic_metrics"))
    task_distribution = mapping(diagnostic.get("task_distribution"))
    if isinstance(task_distribution.get("scopes"), list) and isinstance(
        task_distribution.get("scope_rollups"), Mapping
    ):
        return diagnostic

    graph = mapping(document.get("operator_execution_graph"))
    if not graph:
        return diagnostic
    capture_context = mapping(document.get("capture_context"))
    return build_diagnostic_metrics(graph, temporal, capture_context)


def build_morphology(
    metric_index: Mapping[str, Mapping[str, Any]],
    temporal: Mapping[str, Any],
) -> dict[str, Any]:
    """Describe structural execution mechanisms, not runtime conditions."""
    mechanisms = []
    if positive(metric_index, "fdw_dispatch_count"):
        mechanisms.append("postgres_fdw")
    if positive(metric_index, "citus_task_count"):
        mechanisms.append("citus_task_fanout")
    if positive(metric_index, "repartition_stage_count") or positive(
        metric_index, "repartition_marker_count"
    ):
        mechanisms.append("citus_repartition")
    if boolean_metric(metric_index, "regional_aggregate_observed"):
        mechanisms.append("regional_aggregation")

    parallel = mapping(temporal.get("parallelism_layers"))
    postgres = mapping(parallel.get("postgresql_parallel_query_inside_task"))
    if str(postgres.get("status", "")).startswith("observed"):
        mechanisms.append("postgresql_parallel_query")

    return {
        "mechanisms": sorted(set(mechanisms)),
        "semantic_scope": semantic_scope(metric_index),
    }


def semantic_scope(metric_index: Mapping[str, Mapping[str, Any]]) -> str:
    if positive(metric_index, "repartition_stage_count") or positive(
        metric_index, "repartition_marker_count"
    ):
        return "repartition_join"
    if boolean_metric(metric_index, "regional_aggregate_observed"):
        return "regional_reduction"
    if positive(metric_index, "fdw_dispatch_count"):
        return "remote_fdw"
    return "local_or_unknown"


def metric_ledger(
    metric_index: Mapping[str, Mapping[str, Any]],
    metric_ids: tuple[str, ...],
    *,
    aggregation: str,
) -> dict[str, Any]:
    values = {}
    for metric_id in metric_ids:
        metric = metric_index.get(metric_id)
        if metric is None or metric.get("value") is None:
            continue
        if not metric_is_usable(metric):
            continue
        values[metric_id] = compact_metric(metric_id, metric)
    return {"aggregation": aggregation, "values": values}


def compact_metric(metric_id: str, metric: Mapping[str, Any]) -> dict[str, Any]:
    catalog_spec = METRIC_BY_ID.get(metric_id)
    result = with_measurement_definition(
        {
            "value": json_value(metric.get("value")),
            "unit": metric.get("unit"),
            "measurement_kind": (
                catalog_spec.measurement_kind
                if catalog_spec is not None
                else metric.get("measurement_kind") or "derived"
            ),
            "availability": metric.get("availability") or "observed",
            "coverage_status": metric_coverage_status(metric),
        },
        metric_definition_id=f"metric_catalog.{metric_id}.v1",
        scope_semantics=(
            f"metric_domain:{catalog_spec.domain_id}"
            if catalog_spec is not None
            else "canonical_metric"
        ),
        payload_semantics=(
            "postgres_stream_including_tls_framing"
            if metric_id == "region_to_gac_payload_bytes"
            else "citus_tuple_data_received_result_field"
            if metric_id == "worker_to_region_task_payload_bytes"
            else CITUS_FETCH_BATCH_BYTE_SEMANTICS
            if metric_id == "repartition_transfer_bytes"
            else None
        ),
        aggregation_law="metric_catalog_definition",
    )
    for name in ("scope", "source", "attribution"):
        if metric.get(name) is not None:
            result[name] = json_value(metric.get(name))
    return result


def summarize_metric_coverage(
    metric_index: Mapping[str, Mapping[str, Any]], metric_ids: tuple[str, ...]
) -> dict[str, list[str]]:
    partial = []
    unavailable = []
    for metric_id in metric_ids:
        metric = metric_index.get(metric_id)
        if metric is None or metric.get("value") is None:
            continue
        status = metric_coverage_status(metric)
        if status == "partial":
            partial.append(metric_id)
        elif not metric_is_usable(metric):
            unavailable.append(metric_id)
    return {
        "partial_metric_ids": sorted(set(partial)),
        "unavailable_metric_ids": sorted(set(unavailable)),
    }


def metric_is_usable(metric: Mapping[str, Any]) -> bool:
    if metric.get("availability") not in (None, "observed"):
        return False
    return metric_coverage_status(metric) not in {
        "ambiguous",
        "invalid",
        "missing",
        "unavailable",
        "unsupported",
    }


def metric_coverage_status(metric: Mapping[str, Any]) -> str:
    return str(mapping(metric.get("coverage")).get("status") or "complete")


def observed_value(
    value: float,
    unit: str,
    *,
    source: str,
    metric_definition_id: str,
    scope_semantics: str,
    aggregation_law: str,
) -> dict[str, Any]:
    return with_measurement_definition(
        {
            "value": value,
            "unit": unit,
            "measurement_kind": "observed",
            "availability": "observed",
            "coverage_status": "complete",
            "source": source,
        },
        metric_definition_id=metric_definition_id,
        scope_semantics=scope_semantics,
        aggregation_law=aggregation_law,
    )


def derived_value(
    value: float,
    unit: str,
    *,
    metric_definition_id: str,
    scope_semantics: str,
    aggregation_law: str,
) -> dict[str, Any]:
    return with_measurement_definition(
        {
            "value": value,
            "unit": unit,
            "measurement_kind": "derived",
            "availability": "observed",
            "coverage_status": "complete",
        },
        metric_definition_id=metric_definition_id,
        scope_semantics=scope_semantics,
        aggregation_law=aggregation_law,
    )


def index_metrics(snapshot: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    result = {}
    for metric in mapping(snapshot.get("metrics")).get("values", []):
        if isinstance(metric, Mapping) and metric.get("metric_id"):
            result[str(metric["metric_id"])] = metric
    return result


def end_to_end_duration_ms(snapshot: Mapping[str, Any]) -> float | None:
    outcomes = mapping(mapping(snapshot.get("results")).get("outcomes"))
    for name in ("duration_ms", "gac_plan_runtime_ms", "execution_time_ms"):
        value = finite_number(outcomes.get(name))
        if value is not None:
            return value
    return None


def positive(
    metric_index: Mapping[str, Mapping[str, Any]], metric_id: str
) -> bool:
    metric = metric_index.get(metric_id)
    value = finite_number(metric.get("value")) if metric else None
    return value is not None and value > 0


def boolean_metric(
    metric_index: Mapping[str, Mapping[str, Any]], metric_id: str
) -> bool:
    metric = metric_index.get(metric_id)
    return bool(metric and metric.get("value") is True)


def finite_number(value: Any) -> float | None:
    value_type = type(value)
    if value_type is float:
        return None if (value != value or value in (float("inf"), float("-inf"))) else value
    if value_type is int:
        return float(value)
    if value is None or value_type is bool:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def mapping(value: Any) -> Mapping[str, Any]:
    if type(value) is dict:
        return value
    return value if isinstance(value, Mapping) else {}
