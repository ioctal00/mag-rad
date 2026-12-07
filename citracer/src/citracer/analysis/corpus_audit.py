from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.analysis.accounting import build_execution_account
from citracer.core.model import TraceContractError, json_value


CORPUS_AUDIT_SCHEMA = "citracer-accounting-corpus-audit"


def audit_accounting_corpus(
    panel_result: Mapping[str, Any],
    selection: Mapping[str, Any],
    documents: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Audit whether selected corpus pairs support accounting comparisons."""
    runs = indexed_objects(panel_result.get("runs"), "execution_id")
    comparisons = indexed_objects(panel_result.get("comparisons"), "comparison_id")
    accounts: dict[str, Mapping[str, Any]] = {}

    def account(execution_id: str) -> Mapping[str, Any]:
        if execution_id not in accounts:
            document = documents.get(execution_id)
            if document is None:
                raise TraceContractError(f"trace document is missing for {execution_id}")
            accounts[execution_id] = build_execution_account(document)
        return accounts[execution_id]

    pair_results = []
    for spec in selected_objects(selection, "pairs", "comparison_id"):
        comparison_id = str(spec["comparison_id"])
        comparison = comparisons.get(comparison_id)
        if comparison is None:
            pair_results.append(
                unavailable_pair(comparison_id, str(spec.get("family") or "unknown"))
            )
            continue
        before_id = str(comparison.get("before_execution_id") or "")
        after_id = str(comparison.get("after_execution_id") or "")
        findings = common_pair_findings(
            comparison,
            runs.get(before_id),
            runs.get(after_id),
            documents.get(before_id),
            documents.get(after_id),
        )
        before_account = after_account = None
        if before_id in documents and after_id in documents:
            before_account = account(before_id)
            after_account = account(after_id)
            findings.extend(
                family_findings(
                    str(spec.get("family") or "unknown"),
                    spec,
                    documents[before_id],
                    documents[after_id],
                    before_account,
                    after_account,
                )
            )
        pair_results.append(
            {
                "comparison_id": comparison_id,
                "family": spec.get("family"),
                "before_execution_id": before_id,
                "after_execution_id": after_id,
                "status": pair_status(findings),
                "trace_tokens": {
                    "before": trace_token(before_account),
                    "after": trace_token(after_account),
                },
                "findings": findings,
            }
        )

    capability_results = []
    for spec in selected_objects(selection, "capabilities", "execution_id"):
        execution_id = str(spec["execution_id"])
        run = runs.get(execution_id)
        document = documents.get(execution_id)
        findings = single_run_findings(run, document)
        execution_account = account(execution_id) if document is not None else None
        if execution_account is not None:
            findings.extend(
                capability_findings(
                    str(spec.get("family") or "unknown"),
                    execution_account,
                    document,
                )
            )
        capability_results.append(
            {
                "execution_id": execution_id,
                "family": spec.get("family"),
                "status": capability_status(findings),
                "trace_token": trace_token(execution_account),
                "findings": findings,
            }
        )

    return {
        "schema": CORPUS_AUDIT_SCHEMA,
        "contract_status": "evolving",
        "corpus_ref": selection.get("corpus_ref"),
        "scope": {
            "pair_count": len(pair_results),
            "capability_count": len(capability_results),
            "families": sorted(
                {
                    str(item.get("family"))
                    for item in pair_results + capability_results
                    if item.get("family")
                }
            ),
        },
        "summary": summarize_results(pair_results, capability_results),
        "pairs": pair_results,
        "capabilities": capability_results,
        "policy": {
            "purpose": (
                "Check whether existing traces are suitable inputs for later "
                "accounting and diff work; this audit does not rank performance."
            ),
            "missing_is_zero": False,
            "wan_cost_overlay": "excluded",
        },
    }


def common_pair_findings(
    comparison: Mapping[str, Any],
    before_run: Mapping[str, Any] | None,
    after_run: Mapping[str, Any] | None,
    before_document: Mapping[str, Any] | None,
    after_document: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    findings = []
    if before_run is None or after_run is None:
        findings.append(finding("run_records", "failed", "One or both run records are missing."))
        return findings
    findings.append(
        finding(
            "run_completion",
            "passed" if runs_complete(before_run, after_run) else "failed",
            "Both executions and their trace validations are complete."
            if runs_complete(before_run, after_run)
            else "At least one execution or trace validation is incomplete.",
        )
    )
    findings.append(
        finding(
            "trace_documents",
            "passed" if before_document is not None and after_document is not None else "failed",
            "Both trace documents are available."
            if before_document is not None and after_document is not None
            else "At least one trace document is unavailable.",
        )
    )
    before_dataset = before_run.get("dataset_snapshot_id")
    after_dataset = after_run.get("dataset_snapshot_id")
    same_dataset = bool(before_dataset and before_dataset == after_dataset)
    findings.append(
        finding(
            "dataset_compatibility",
            "passed" if same_dataset else "failed",
            "Both executions use the same captured dataset snapshot."
            if same_dataset
            else (
                "Dataset snapshots differ; accounting changes cannot be isolated "
                "to the declared action."
            ),
            before=before_dataset,
            after=after_dataset,
        )
    )
    validation = mapping(comparison.get("result_validation"))
    result_contract = mapping(comparison.get("result_contract"))
    result_ok = (
        validation.get("status") == "passed"
        and result_contract.get("status") == "equivalent"
    )
    findings.append(
        finding(
            "result_contract",
            "passed" if result_ok else "failed",
            "The declared exact result contract passed."
            if result_ok
            else "The before/after result contract did not pass.",
        )
    )
    return findings


def single_run_findings(
    run: Mapping[str, Any] | None, document: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    if run is None:
        return [finding("run_record", "failed", "Run record is missing.")]
    return [
        finding(
            "run_completion",
            "passed" if runs_complete(run) else "failed",
            "Execution and trace validation are complete."
            if runs_complete(run)
            else "Execution or trace validation is incomplete.",
        ),
        finding(
            "trace_document",
            "passed" if document is not None else "failed",
            "Trace document is available."
            if document is not None
            else "Trace document is unavailable.",
        ),
    ]


def family_findings(
    family: str,
    spec: Mapping[str, Any],
    before_document: Mapping[str, Any],
    after_document: Mapping[str, Any],
    before_account: Mapping[str, Any],
    after_account: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if family == "fetch_size":
        return fetch_size_findings(
            before_document, after_document, before_account, after_account
        )
    if family == "work_mem":
        return work_mem_findings(
            spec, before_document, after_document, before_account, after_account
        )
    if family == "hot_shard":
        return hot_shard_findings(before_account, after_account)
    if family == "repartition_work_mem":
        return repartition_findings(
            spec, before_document, after_document, before_account, after_account
        )
    if family == "negative_control":
        return negative_control_findings(spec, before_account, after_account)
    return [finding("family", "warning", f"No specialized audit exists for {family!r}.")]


def fetch_size_findings(
    before_document: Mapping[str, Any],
    after_document: Mapping[str, Any],
    before_account: Mapping[str, Any],
    after_account: Mapping[str, Any],
) -> list[dict[str, Any]]:
    before_sizes = fdw_option_values(before_document, "fetch_size")
    after_sizes = fdw_option_values(after_document, "fetch_size")
    findings = [
        finding(
            "effective_fetch_size",
            "passed" if before_sizes and after_sizes and before_sizes != after_sizes else "failed",
            "Captured FDW context confirms a changed fetch_size."
            if before_sizes and after_sizes and before_sizes != after_sizes
            else "The expected fetch_size change is not visible in captured FDW context.",
            before=before_sizes,
            after=after_sizes,
        )
    ]
    findings.extend(stable_boundary_flow_findings(before_account, after_account))
    return findings


def work_mem_findings(
    spec: Mapping[str, Any],
    before_document: Mapping[str, Any],
    after_document: Mapping[str, Any],
    before_account: Mapping[str, Any],
    after_account: Mapping[str, Any],
) -> list[dict[str, Any]]:
    scope = mapping(spec.get("settings_scope"))
    before_values = effective_setting_values(before_document, "work_mem", scope)
    after_values = effective_setting_values(after_document, "work_mem", scope)
    findings = [
        finding(
            "effective_work_mem",
            "passed"
            if before_values and after_values and before_values != after_values
            else "failed",
            "Target-backend effective settings confirm the work_mem change."
            if before_values and after_values and before_values != after_values
            else "The expected work_mem change is not visible on target backends.",
            before=before_values,
            after=after_values,
        )
    ]
    findings.extend(stable_boundary_flow_findings(before_account, after_account))
    before_materialization = materialization_signature(before_account)
    after_materialization = materialization_signature(after_account)
    findings.append(
        finding(
            "materialization_account",
            "passed"
            if before_materialization and before_materialization != after_materialization
            else "warning",
            "Materialization ledger records a before/after change."
            if before_materialization and before_materialization != after_materialization
            else "No materialization-ledger change was observed for this work_mem pair.",
            before=before_materialization,
            after=after_materialization,
        )
    )
    return findings


def hot_shard_findings(
    before_account: Mapping[str, Any], after_account: Mapping[str, Any]
) -> list[dict[str, Any]]:
    before_workers = distribution_rollup(before_account, "workers")
    after_workers = distribution_rollup(after_account, "workers")
    before_shards = distribution_rollup(before_account, "shards")
    after_shards = distribution_rollup(after_account, "shards")
    before_isf = distribution_stat(before_workers, "input_rows", "isf")
    after_isf = distribution_stat(after_workers, "input_rows", "isf")
    before_total = distribution_stat(before_workers, "input_rows", "sum")
    after_total = distribution_stat(after_workers, "input_rows", "sum")
    shard_count_stable = (
        before_shards.get("entity_count")
        and before_shards.get("entity_count") == after_shards.get("entity_count")
    )
    return [
        finding(
            "scoped_worker_distribution",
            (
                "passed"
                if before_isf is not None
                and after_isf is not None
                and after_isf > before_isf
                else "failed"
            ),
            "Worker-scoped input distribution detects the intended concentration."
            if before_isf is not None and after_isf is not None and after_isf > before_isf
            else "Worker-scoped input distribution does not distinguish the placement states.",
            before={"input_rows_isf": before_isf},
            after={"input_rows_isf": after_isf},
        ),
        finding(
            "hot_shard_accounting_invariants",
            "passed"
            if before_total == after_total and shard_count_stable
            else "failed",
            "Total input rows and observed shard count remain stable across placement."
            if before_total == after_total and shard_count_stable
            else "Total input rows or observed shard count changed across placement.",
            before={
                "input_rows": before_total,
                "shard_count": before_shards.get("entity_count"),
            },
            after={
                "input_rows": after_total,
                "shard_count": after_shards.get("entity_count"),
            },
        ),
    ]


def repartition_findings(
    spec: Mapping[str, Any],
    before_document: Mapping[str, Any],
    after_document: Mapping[str, Any],
    before_account: Mapping[str, Any],
    after_account: Mapping[str, Any],
) -> list[dict[str, Any]]:
    findings = work_mem_findings(
        spec, before_document, after_document, before_account, after_account
    )
    before_rollups = repartition_boundary_rollups(before_account)
    after_rollups = repartition_boundary_rollups(after_account)
    before_count = sum(item.get("record_count") or 0 for item in before_rollups.values())
    after_count = sum(item.get("record_count") or 0 for item in after_rollups.values())
    same_count = (
        before_count > 0
        and before_count == after_count
        and set(before_rollups) == set(after_rollups)
    )
    findings.append(
        finding(
            "repartition_boundary_shape",
            "passed" if same_count else "failed",
            "Both accounts contain the same number of typed repartition transfer batches."
            if same_count
            else "Typed repartition transfer-batch counts differ or are missing.",
            before={
                kind: rollup.get("record_count")
                for kind, rollup in before_rollups.items()
            },
            after={
                kind: rollup.get("record_count")
                for kind, rollup in after_rollups.items()
            },
        )
    )
    coverage = {
        "before": repartition_boundary_coverage(before_rollups, "bytes"),
        "after": repartition_boundary_coverage(after_rollups, "bytes"),
    }
    coordinator_coverage = [
        side.get("worker_to_region_repartition", "missing")
        for side in coverage.values()
    ]
    coordinator_complete = all(
        value == "complete" for value in coordinator_coverage
    )
    findings.append(
        finding(
            "repartition_coordinator_fetch_byte_coverage",
            "passed" if coordinator_complete else "warning",
            "Direct batch bytes cover all worker-to-coordinator repartition fetches."
            if coordinator_complete
            else "Worker-to-coordinator repartition fetch byte coverage is incomplete.",
            before=coverage["before"],
            after=coverage["after"],
        )
    )
    worker_coverage = [
        side.get("worker_to_worker_repartition", "missing")
        for side in coverage.values()
    ]
    worker_status = (
        "passed"
        if all(value == "complete" for value in worker_coverage)
        else "warning"
    )
    findings.append(
        finding(
            "repartition_worker_fetch_byte_capability",
            worker_status,
            (
                "Direct batch bytes cover all worker-to-worker repartition fetches."
                if worker_status == "passed"
                else "Worker-to-worker repartition fetch byte evidence is incomplete; "
                "current captures should provide target-file measurements."
            ),
            before=coverage["before"],
            after=coverage["after"],
        )
    )
    before_rows = repartition_row_signature(before_account)
    after_rows = repartition_row_signature(after_account)
    before_row_coverage = repartition_row_coverage(before_account)
    after_row_coverage = repartition_row_coverage(after_account)
    rows_complete = all(
        value == "complete"
        for value in [*before_row_coverage.values(), *after_row_coverage.values()]
    )
    findings.append(
        finding(
            "repartition_row_account_coverage",
            "passed" if rows_complete else "warning",
            "Repartition row-account totals cover all worker-target consumer plans."
            if rows_complete
            else (
                "Repartition row-account totals cover only part of the worker-target "
                "consumer plans."
            ),
            before={"values": before_rows, "coverage": before_row_coverage},
            after={"values": after_rows, "coverage": after_row_coverage},
        )
    )
    placement = repartition_target_placement(before_document, after_document)
    findings.append(
        finding(
            "repartition_consumer_placement_scope",
            "informational",
            (
                "Worker consumer row totals are complete for their placement scope. "
                "Coordinator-local target partitions are retained as a separate typed "
                "boundary and are not silently added to worker-plan row totals."
            ),
            before=placement["before"],
            after=placement["after"],
        )
    )
    return findings


def negative_control_findings(
    spec: Mapping[str, Any],
    before_account: Mapping[str, Any], after_account: Mapping[str, Any]
) -> list[dict[str, Any]]:
    before_morphology = mapping(before_account.get("morphology"))
    after_morphology = mapping(after_account.get("morphology"))
    same_morphology = (
        before_morphology.get("mechanisms") == after_morphology.get("mechanisms")
        and before_morphology.get("semantic_scope")
        == after_morphology.get("semantic_scope")
    )
    before_rows = dimension_value(boundary_rollup(before_account, "region_to_gac"), "rows")
    after_rows = dimension_value(boundary_rollup(after_account, "region_to_gac"), "rows")
    return [
        finding(
            "negative_control_declared_intervention",
            "passed" if spec.get("declared_intervention") is False else "failed",
            "The control pair explicitly declares that no intervention occurred."
            if spec.get("declared_intervention") is False
            else "The control pair does not explicitly declare an intervention-free run.",
            after=spec.get("declared_intervention"),
        ),
        finding(
            "negative_control_morphology",
            "passed" if same_morphology else "warning",
            "Repeated execution preserves the observed execution mechanisms."
            if same_morphology
            else "Repeated execution changed the observed execution mechanisms.",
            before=before_morphology,
            after=after_morphology,
        ),
        finding(
            "negative_control_region_to_gac_rows",
            "passed" if before_rows is not None and before_rows == after_rows else "warning",
            "Repeated execution preserves typed region-to-GAC row flow."
            if before_rows is not None and before_rows == after_rows
            else "Repeated execution changed or did not expose region-to-GAC row flow.",
            before=before_rows,
            after=after_rows,
        ),
    ]


def capability_findings(
    family: str,
    account: Mapping[str, Any],
    document: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if family != "repartition":
        return [finding("family", "warning", f"No capability audit exists for {family!r}.")]
    mechanisms = set(mapping(account.get("morphology")).get("mechanisms") or [])
    rollups = repartition_boundary_rollups(account)
    record_count = sum(item.get("record_count") or 0 for item in rollups.values())
    scopes = mapping(
        mapping(mapping(account.get("ledgers")).get("distribution")).get(
            "scope_rollups"
        )
    )
    scope_counts = {
        name: mapping(scopes.get(name)).get("entity_count")
        for name in ("workers", "relations", "shards")
    }
    coordinator_bytes = dimension_coverage(
        rollups.get("worker_to_region_repartition", {}), "bytes"
    )
    worker_bytes = dimension_coverage(
        rollups.get("worker_to_worker_repartition", {}), "bytes"
    )
    findings = [
        finding(
            "repartition_morphology",
            "passed"
            if "citus_repartition" in mechanisms and record_count > 0
            else "failed",
            "Trace contains repartition morphology and typed transfer-batch boundaries."
            if "citus_repartition" in mechanisms and record_count > 0
            else "Repartition morphology or typed transfer boundaries are missing.",
            after={
                kind: rollup.get("record_count")
                for kind, rollup in rollups.items()
            },
        ),
        finding(
            "repartition_scopes",
            "passed" if all((value or 0) > 0 for value in scope_counts.values()) else "failed",
            "Worker, relation, and shard scope rollups are populated."
            if all((value or 0) > 0 for value in scope_counts.values())
            else "One or more repartition scope rollups are empty.",
            after=scope_counts,
        ),
        finding(
            "repartition_coordinator_fetch_byte_coverage",
            "passed" if coordinator_bytes == "complete" else "warning",
            "Direct batch bytes cover all worker-to-coordinator repartition fetches."
            if coordinator_bytes == "complete"
            else "Worker-to-coordinator repartition fetch byte coverage is incomplete.",
            after={
                kind: dimension_summary(rollup, "bytes")
                for kind, rollup in rollups.items()
            },
        ),
    ]
    findings.append(
        finding(
            "repartition_worker_fetch_byte_capability",
            "passed"
            if worker_bytes == "complete"
            else "warning",
            (
                "Direct batch bytes cover all worker-to-worker repartition fetches."
                if worker_bytes == "complete"
                else "Worker-to-worker repartition fetch byte evidence is incomplete; "
                "current captures should provide target-file measurements."
            ),
            after={
                kind: dimension_summary(rollup, "bytes")
                for kind, rollup in rollups.items()
            },
        )
    )
    if document is not None:
        findings.append(
            finding(
                "repartition_consumer_placement_scope",
                "informational",
                (
                    "Target partitions are separated into worker and coordinator-local "
                    "placements; worker-plan row totals cover only the worker subset."
                ),
                after=target_placement_summary(document),
            )
        )
    return findings


def repartition_target_placement(
    before_document: Mapping[str, Any], after_document: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "before": target_placement_summary(before_document),
        "after": target_placement_summary(after_document),
    }


def target_placement_summary(document: Mapping[str, Any]) -> dict[str, int]:
    summary = mapping(mapping(document.get("intermediate_result_graph")).get("summary"))
    return {
        "total_target_partitions": int(summary.get("target_partition_count") or 0),
        "worker_target_partitions": int(
            summary.get("worker_target_partition_count") or 0
        ),
        "coordinator_target_partitions": int(
            summary.get("coordinator_target_partition_count") or 0
        ),
    }


def stable_boundary_flow_findings(
    before_account: Mapping[str, Any], after_account: Mapping[str, Any]
) -> list[dict[str, Any]]:
    before = boundary_rollup(before_account, "region_to_gac")
    after = boundary_rollup(after_account, "region_to_gac")
    before_rows = dimension_value(before, "rows")
    after_rows = dimension_value(after, "rows")
    bytes_observed = (
        dimension_coverage(before, "bytes") == "complete"
        and dimension_coverage(after, "bytes") == "complete"
    )
    return [
        finding(
            "region_to_gac_row_invariant",
            "passed" if before_rows is not None and before_rows == after_rows else "warning",
            "Typed region-to-GAC row flow is stable across the pair."
            if before_rows is not None and before_rows == after_rows
            else "Typed region-to-GAC row flow changed or is unavailable.",
            before=before_rows,
            after=after_rows,
        ),
        finding(
            "region_to_gac_payload_coverage",
            "passed" if bytes_observed else "warning",
            "Application-stream payload bytes are directly observed on every regional branch."
            if bytes_observed
            else "Application-stream payload byte coverage is incomplete.",
            before=dimension_summary(before, "bytes"),
            after=dimension_summary(after, "bytes"),
        ),
    ]


def materialization_signature(account: Mapping[str, Any]) -> dict[str, Any]:
    values = mapping(mapping(mapping(account.get("ledgers")).get("materialization")).get("values"))
    result = {}
    for metric_id in (
        "statement_temp_written_blocks_max",
        "statement_temp_read_blocks_max",
        "statement_spill_count",
        "spill_operator_count",
        "external_sort_operator_count",
        "multi_batch_hash_operator_count",
    ):
        metric = mapping(values.get(metric_id))
        if metric.get("value") is not None:
            result[metric_id] = metric.get("value")
    return result


def repartition_row_signature(account: Mapping[str, Any]) -> dict[str, Any]:
    values = mapping(mapping(mapping(account.get("ledgers")).get("dataflow")).get("values"))
    result = {}
    for metric_id in (
        "side_a_partitioned_rows",
        "side_b_partitioned_rows",
        "target_partition_input_rows",
        "join_output_rows",
    ):
        metric = mapping(values.get(metric_id))
        if metric.get("value") is not None:
            result[metric_id] = metric.get("value")
    return result


def repartition_row_coverage(account: Mapping[str, Any]) -> dict[str, str]:
    values = mapping(mapping(mapping(account.get("ledgers")).get("dataflow")).get("values"))
    return {
        metric_id: str(mapping(values.get(metric_id)).get("coverage_status") or "missing")
        for metric_id in (
            "side_a_partitioned_rows",
            "side_b_partitioned_rows",
            "target_partition_input_rows",
            "join_output_rows",
        )
    }


def fdw_option_values(document: Mapping[str, Any], option: str) -> list[str]:
    content = mapping(mapping(document.get("context_snapshot")).get("content"))
    servers = mapping(content.get("fdw_options")).get("servers")
    values = set()
    if isinstance(servers, list):
        for server in servers:
            if not isinstance(server, Mapping):
                continue
            value = mapping(server.get("options")).get(option)
            if value is not None:
                values.add(str(value))
    return sorted(values)


def effective_setting_values(
    document: Mapping[str, Any], setting: str, scope: Mapping[str, Any]
) -> list[dict[str, str]]:
    values = set()
    for item in walk_mappings(document):
        settings = mapping(item.get("effective_settings"))
        raw = settings.get(setting)
        value = mapping(raw).get("value") if isinstance(raw, Mapping) else raw
        if value is None or not setting_scope_matches(item, scope):
            continue
        node = str(item.get("node_id") or item.get("node") or item.get("worker_host") or "unknown")
        region = str(item.get("region") or "")
        values.add((node, region, str(value)))
    return [
        {"node": node, "region": region, "value": value}
        for node, region, value in sorted(values)
    ]


def setting_scope_matches(item: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    region = scope.get("region")
    if region is not None and str(item.get("region") or "") != str(region):
        return False
    node_contains = scope.get("node_contains")
    if node_contains is not None:
        node = str(item.get("node_id") or item.get("node") or item.get("worker_host") or "")
        needles = [node_contains] if isinstance(node_contains, str) else node_contains
        if not isinstance(needles, list) or not any(str(value) in node for value in needles):
            return False
    return True


def walk_mappings(value: Any):
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from walk_mappings(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_mappings(child)


def boundary_rollup(account: Mapping[str, Any], boundary_kind: str) -> Mapping[str, Any]:
    typed = mapping(
        mapping(mapping(account.get("ledgers")).get("dataflow")).get(
            "typed_boundaries"
        )
    )
    return mapping(mapping(typed.get("rollups")).get(boundary_kind))


def repartition_boundary_rollups(
    account: Mapping[str, Any],
) -> dict[str, Mapping[str, Any]]:
    result = {}
    for boundary_kind in (
        "worker_to_worker_repartition",
        "worker_to_region_repartition",
    ):
        rollup = boundary_rollup(account, boundary_kind)
        if rollup.get("record_count"):
            result[boundary_kind] = rollup
    return result


def repartition_boundary_coverage(
    rollups: Mapping[str, Mapping[str, Any]], dimension: str
) -> dict[str, str]:
    return {
        boundary_kind: dimension_coverage(rollup, dimension)
        for boundary_kind, rollup in rollups.items()
    }


def distribution_rollup(account: Mapping[str, Any], scope: str) -> Mapping[str, Any]:
    distribution = mapping(mapping(account.get("ledgers")).get("distribution"))
    return mapping(mapping(distribution.get("scope_rollups")).get(scope))


def distribution_stat(rollup: Mapping[str, Any], dimension: str, statistic: str) -> float | None:
    value = mapping(
        mapping(mapping(rollup.get("dimensions")).get(dimension)).get("values")
    ).get(statistic)
    raw = mapping(value).get("value")
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def dimension_summary(rollup: Mapping[str, Any], dimension: str) -> dict[str, Any]:
    value = mapping(mapping(rollup.get("dimensions")).get(dimension))
    return {
        name: value.get(name)
        for name in (
            "value",
            "unit",
            "measurement_kind",
            "coverage_status",
            "observed_record_count",
            "record_count",
        )
        if value.get(name) is not None
    }


def dimension_value(rollup: Mapping[str, Any], dimension: str) -> float | None:
    value = mapping(mapping(rollup.get("dimensions")).get(dimension)).get("value")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def dimension_coverage(rollup: Mapping[str, Any], dimension: str) -> str:
    return str(
        mapping(mapping(rollup.get("dimensions")).get(dimension)).get(
            "coverage_status"
        )
        or "missing"
    )


def finding(
    code: str,
    status: str,
    message: str,
    *,
    before: Any = None,
    after: Any = None,
) -> dict[str, Any]:
    result = {"code": code, "status": status, "message": message}
    if before is not None:
        result["before"] = json_value(before)
    if after is not None:
        result["after"] = json_value(after)
    return result


def pair_status(findings: list[Mapping[str, Any]]) -> str:
    if any(item.get("status") == "failed" for item in findings):
        return "not_comparable"
    if any(item.get("status") == "warning" for item in findings):
        return "review"
    return "ready"


def capability_status(findings: list[Mapping[str, Any]]) -> str:
    if any(item.get("status") == "failed" for item in findings):
        return "unavailable"
    if any(item.get("status") == "warning" for item in findings):
        return "partial"
    return "ready"


def summarize_results(
    pairs: list[Mapping[str, Any]], capabilities: list[Mapping[str, Any]]
) -> dict[str, Any]:
    return {
        "pair_status_counts": status_counts(pairs),
        "capability_status_counts": status_counts(capabilities),
        "ready_comparison_ids": [
            item["comparison_id"] for item in pairs if item.get("status") == "ready"
        ],
        "review_comparison_ids": [
            item["comparison_id"] for item in pairs if item.get("status") == "review"
        ],
        "not_comparable_comparison_ids": [
            item["comparison_id"]
            for item in pairs
            if item.get("status") == "not_comparable"
        ],
    }


def status_counts(items: list[Mapping[str, Any]]) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in items:
        status = str(item.get("status") or "unknown")
        result[status] = result.get(status, 0) + 1
    return dict(sorted(result.items()))


def runs_complete(*runs: Mapping[str, Any]) -> bool:
    return all(
        run.get("status") == "complete"
        and run.get("evidence_status") == "complete"
        and mapping(run.get("trace_validation")).get("status") == "passed"
        and mapping(mapping(run.get("trace_validation")).get("validation")).get("complete") is True
        for run in runs
    )


def trace_token(account: Mapping[str, Any] | None) -> Any:
    return mapping(mapping(account or {}).get("trace")).get("trace_token")


def unavailable_pair(comparison_id: str, family: str) -> dict[str, Any]:
    return {
        "comparison_id": comparison_id,
        "family": family,
        "status": "not_comparable",
        "findings": [
            finding("comparison_record", "failed", "Comparison record is missing.")
        ],
    }


def selected_objects(
    selection: Mapping[str, Any], field: str, identity_field: str
) -> list[Mapping[str, Any]]:
    values = selection.get(field)
    if not isinstance(values, list):
        return []
    result = []
    for index, value in enumerate(values):
        if not isinstance(value, Mapping) or not value.get(identity_field):
            raise TraceContractError(
                f"selection {field}[{index}] must contain {identity_field}"
            )
        result.append(value)
    return result


def indexed_objects(value: Any, identity_field: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(value, list):
        return {}
    return {
        str(item[identity_field]): item
        for item in value
        if isinstance(item, Mapping) and item.get(identity_field)
    }


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
