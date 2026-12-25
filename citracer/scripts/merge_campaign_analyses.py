#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from statistics import median
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from citracer.analysis.corpus_dataset import (  # noqa: E402
    build_state_eligibility_rows,
    build_state_feature_matrix_rows,
    build_state_feature_rows,
    collect_capture_rows,
    dataset_id,
    dataset_quality_summary,
    file_record,
    source_campaign_records,
)
from citracer.comparison.trial_diff import (  # noqa: E402
    classify_change_review,
    cohort_measurement_physical_domain,
)

REVIEW_GROUP_ORDER = {
    "repeat_supported_physical_changes": 0,
    "physical_changes_with_observed_variation": 1,
    "timing_and_scheduling_context": 2,
    "availability_and_comparability": 3,
}
PHYSICAL_DOMAIN_ORDER = {
    "morphology": 0,
    "dataflow": 1,
    "materialization": 2,
    "distribution": 3,
    "structure": 4,
    "timing_and_scheduling": 5,
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Merge compact Citracer campaign analyses without copying raw traces."
    )
    parser.add_argument("campaign", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()

    summary = merge_campaign_analyses(args.campaign, args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["ready"] else 2


def merge_campaign_analyses(campaigns: list[Path], output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    state_rows: list[dict[str, Any]] = []
    account_rows: list[dict[str, Any]] = []
    diff_rows: list[dict[str, Any]] = []
    cohort_diffs: list[dict[str, Any]] = []
    campaign_rows: list[dict[str, Any]] = []
    measurement_contract: dict[str, str] | None = None
    feature_contract: dict[str, Any] | None = None
    campaign_ids: set[str] = set()

    for campaign_path in campaigns:
        campaign = campaign_path.resolve()
        campaign_id = campaign.name
        if campaign_id in campaign_ids:
            raise ValueError(f"duplicate campaign name: {campaign_id}")
        campaign_ids.add(campaign_id)
        analysis = campaign / "analysis"
        report = read_json(analysis / "analysis-summary.json")
        candidate_measurements = report.get("candidate_measurements")
        if not isinstance(candidate_measurements, dict):
            raise ValueError(f"candidate measurement contract missing in {campaign}")
        if measurement_contract is None:
            measurement_contract = candidate_measurements
        elif candidate_measurements != measurement_contract:
            raise ValueError(f"candidate measurement contract differs in {campaign}")
        candidate_features = report.get("candidate_regime_features")
        if not isinstance(candidate_features, dict):
            raise ValueError(f"candidate regime feature contract missing in {campaign}")
        if feature_contract is None:
            feature_contract = candidate_features
        elif candidate_features != feature_contract:
            raise ValueError(f"candidate regime feature contract differs in {campaign}")

        summary = report.get("summary") or {}
        campaign_rows.append(
            {
                "campaign_id": campaign_id,
                "campaign": str(campaign),
                "scenario_state_count": int(summary.get("scenario_state_count", 0)),
                "observed_capture_count": int(summary.get("observed_capture_count", 0)),
                "complete_capture_count": int(summary.get("complete_capture_count", 0)),
                "ready": bool(summary.get("ready_for_larger_campaign")),
            }
        )

        for row in read_csv(analysis / "state-summary.csv"):
            execution_id = str(row.get("execution_id") or "")
            state_rows.append(
                {
                    "state_id": f"{campaign_id}:{execution_id}",
                    "campaign_id": campaign_id,
                    **row,
                }
            )
        for row in read_jsonl(analysis / "account-index.jsonl"):
            execution_id = str(row.get("execution_id") or "")
            account_rows.append(
                {
                    "state_id": f"{campaign_id}:{execution_id}",
                    "campaign_id": campaign_id,
                    **row,
                }
            )
        diff_summary_path = analysis / "diff-summary.csv"
        if diff_summary_path.is_file():
            for row in read_csv(diff_summary_path):
                comparison_id = str(row.get("comparison_id") or "")
                diff_rows.append(
                    {
                        "comparison_id": f"{campaign_id}:{comparison_id}",
                        "source_comparison_id": comparison_id,
                        "campaign_id": campaign_id,
                        **{
                            key: value
                            for key, value in row.items()
                            if key != "comparison_id"
                        },
                    }
                )
        cohort_path = analysis / "cohort-diffs.json"
        if cohort_path.is_file():
            cohort = read_json(cohort_path)
            for item in cohort.get("comparisons", []):
                if not isinstance(item, dict):
                    continue
                comparison_id = str(item.get("comparison_id") or "")
                before_id = str(item.get("before_execution_id") or "")
                after_id = str(item.get("after_execution_id") or "")
                cohort_diffs.append(
                    {
                        **item,
                        "comparison_id": f"{campaign_id}:{comparison_id}",
                        "source_comparison_id": comparison_id,
                        "campaign_id": campaign_id,
                        "before_state_id": f"{campaign_id}:{before_id}",
                        "after_state_id": f"{campaign_id}:{after_id}",
                    }
                )

    if len(state_rows) != len(account_rows):
        raise ValueError("state and account row counts differ")
    state_ids = [str(row["state_id"]) for row in state_rows]
    if len(state_ids) != len(set(state_ids)):
        raise ValueError("merged state identifiers are not unique")

    enrich_change_review(cohort_diffs, account_rows)

    capture_rows = collect_capture_rows(campaigns, output_dir)
    expected_capture_count = sum(
        row["observed_capture_count"] for row in campaign_rows
    )
    if len(capture_rows) != expected_capture_count:
        raise ValueError(
            "retained capture rows do not match campaign analysis: "
            f"{len(capture_rows)} != {expected_capture_count}"
        )
    capture_state_ids = {str(row["state_id"]) for row in capture_rows}
    if capture_state_ids != set(state_ids):
        raise ValueError("capture and state identifiers differ")

    state_feature_rows = build_state_feature_rows(
        account_rows, feature_contract or {}
    )
    state_feature_matrix_rows = build_state_feature_matrix_rows(
        account_rows, feature_contract or {}
    )
    state_eligibility_rows = build_state_eligibility_rows(
        state_rows,
        account_rows,
        capture_rows,
        cohort_diffs,
        feature_contract or {},
    )
    quality = dataset_quality_summary(capture_rows, state_eligibility_rows)

    write_csv(output_dir / "corpus-state-summary.csv", state_rows)
    write_jsonl(output_dir / "corpus-account-index.jsonl", account_rows)
    write_csv(output_dir / "corpus-captures.csv", capture_rows)
    account_measurements = build_account_measurement_rows(
        account_rows, measurement_contract or {}
    )
    write_csv(output_dir / "corpus-account-measurements.csv", account_measurements)
    measurement_rows = build_measurement_summary_rows(
        account_rows, measurement_contract or {}
    )
    write_csv(output_dir / "corpus-measurement-summary.csv", measurement_rows)
    feature_rows = build_feature_summary_rows(account_rows, feature_contract or {})
    write_csv(output_dir / "corpus-feature-summary.csv", feature_rows)
    write_csv(output_dir / "corpus-state-features.csv", state_feature_rows)
    write_csv(
        output_dir / "corpus-state-feature-matrix.csv",
        state_feature_matrix_rows,
    )
    write_csv(
        output_dir / "corpus-state-eligibility.csv",
        state_eligibility_rows,
    )
    write_csv(output_dir / "corpus-diff-summary.csv", diff_rows)
    write_jsonl(output_dir / "corpus-cohort-diffs.jsonl", cohort_diffs)
    diff_changes = build_diff_change_rows(cohort_diffs)
    write_csv(output_dir / "corpus-diff-changes.csv", diff_changes)
    write_csv(
        output_dir / "corpus-diff-measurement-summary.csv",
        build_diff_measurement_summary_rows(diff_changes),
    )
    repeat_controls = build_same_state_control_rows(state_rows, account_rows)
    write_csv(output_dir / "corpus-repeat-controls.csv", repeat_controls)
    summary = {
        "schema": "citracer-account-corpus",
        "campaign_count": len(campaign_rows),
        "scenario_state_count": len(state_rows),
        "capture_count": sum(row["observed_capture_count"] for row in campaign_rows),
        "complete_capture_count": sum(
            row["complete_capture_count"] for row in campaign_rows
        ),
        "comparison_count": len(cohort_diffs),
        "result_checked_comparison_count": sum(
            item.get("result_check_status") == "passed" for item in cohort_diffs
        ),
        "same_state_repeat_control_count": len(repeat_controls),
        "dataset_quality": quality,
        "change_review_group_counts": count_change_review_groups(diff_changes),
        "ready": bool(campaign_rows) and all(row["ready"] for row in campaign_rows),
        "candidate_measurements": measurement_contract or {},
        "candidate_regime_features": feature_contract or {},
        "campaigns": campaign_rows,
        "files": {
            "states": "corpus-state-summary.csv",
            "accounts": "corpus-account-index.jsonl",
            "captures": "corpus-captures.csv",
            "account_measurements": "corpus-account-measurements.csv",
            "measurements": "corpus-measurement-summary.csv",
            "features": "corpus-feature-summary.csv",
            "state_features": "corpus-state-features.csv",
            "state_feature_matrix": "corpus-state-feature-matrix.csv",
            "state_eligibility": "corpus-state-eligibility.csv",
            "diffs": "corpus-cohort-diffs.jsonl",
            "diff_summary": "corpus-diff-summary.csv",
            "diff_changes": "corpus-diff-changes.csv",
            "diff_measurements": "corpus-diff-measurement-summary.csv",
            "repeat_controls": "corpus-repeat-controls.csv",
            "dataset_manifest": "dataset-manifest.json",
            "dataset_readme": "README.md",
            "data_dictionary": "DATA_DICTIONARY.md",
            "checksums": "SHA256SUMS",
        },
        "interpretation": (
            "The primary analysis unit is one scenario state summarized across "
            "its repetitions. Repetitions estimate within-state variation and are "
            "not independent regime samples. Raw traces remain in their source "
            "campaigns."
        ),
    }
    write_json(output_dir / "corpus-summary.json", summary)
    write_dataset_readme(output_dir / "README.md", summary)
    write_data_dictionary(
        output_dir / "DATA_DICTIONARY.md",
        measurement_contract or {},
        feature_contract or {},
    )
    file_rows = dataset_file_records(
        output_dir,
        state_count=len(state_rows),
        capture_count=len(capture_rows),
        account_measurement_count=len(account_measurements),
        state_feature_count=len(state_feature_rows),
        diff_count=len(cohort_diffs),
        diff_change_count=len(diff_changes),
        repeat_control_count=len(repeat_controls),
    )
    sources = source_campaign_records(campaigns)
    manifest = {
        "schema": "citracer-analysis-dataset",
        "schema_version": 1,
        "dataset_id": dataset_id(sources, file_rows),
        "unit_of_analysis": "scenario_state",
        "repeat_semantics": (
            "Separately captured executions of the same state are retained to "
            "measure within-state variation. They are not independent regime samples "
            "and neither repetition is automatically discarded as cache warm-up."
        ),
        "inclusion_policy": {
            "capture_rows": (
                "Final run records retained by each repetition panel. Transient "
                "orchestration attempts and retry logs are not analytical rows."
            ),
            "distributed_trace_eligible": (
                "Run and execution complete; no SQL timeout; evidence complete; "
                "trace validation valid, complete, passed; trace file and recorded "
                "checksum present."
            ),
            "missing_values": (
                "Unavailable or partial measurements remain empty and carry an "
                "availability status. They are never imputed as zero."
            ),
        },
        "quality": quality,
        "comparison_count": len(cohort_diffs),
        "result_checked_comparison_count": summary[
            "result_checked_comparison_count"
        ],
        "sources": sources,
        "files": file_rows,
    }
    write_json(output_dir / "dataset-manifest.json", manifest)
    write_sha256sums(output_dir / "SHA256SUMS", file_rows)
    return summary


def dataset_file_records(
    output_dir: Path,
    *,
    state_count: int,
    capture_count: int,
    account_measurement_count: int,
    state_feature_count: int,
    diff_count: int,
    diff_change_count: int,
    repeat_control_count: int,
) -> list[dict[str, Any]]:
    known_counts = {
        "corpus-state-summary.csv": state_count,
        "corpus-account-index.jsonl": state_count,
        "corpus-captures.csv": capture_count,
        "corpus-account-measurements.csv": account_measurement_count,
        "corpus-measurement-summary.csv": csv_row_count(
            output_dir / "corpus-measurement-summary.csv"
        ),
        "corpus-feature-summary.csv": csv_row_count(
            output_dir / "corpus-feature-summary.csv"
        ),
        "corpus-state-features.csv": state_feature_count,
        "corpus-state-feature-matrix.csv": state_count,
        "corpus-state-eligibility.csv": state_count,
        "corpus-diff-summary.csv": diff_count,
        "corpus-cohort-diffs.jsonl": diff_count,
        "corpus-diff-changes.csv": diff_change_count,
        "corpus-diff-measurement-summary.csv": csv_row_count(
            output_dir / "corpus-diff-measurement-summary.csv"
        ),
        "corpus-repeat-controls.csv": repeat_control_count,
    }
    records = [
        file_record(output_dir / name, row_count=count)
        for name, count in known_counts.items()
    ]
    records.extend(
        [
            file_record(output_dir / "corpus-summary.json"),
            file_record(output_dir / "README.md"),
            file_record(output_dir / "DATA_DICTIONARY.md"),
        ]
    )
    return sorted(records, key=lambda item: str(item["path"]))


def write_dataset_readme(path: Path, summary: dict[str, Any]) -> None:
    quality = summary["dataset_quality"]
    content = f"""# Citracer analysis dataset

This directory is the compact, auditable analytical projection of one Citracer
campaign. It connects concrete SQL captures, repeated scenario states, typed
execution accounts, declared before/after comparisons, and provisional regime
features without copying the raw trace corpus.

The dataset supports three questions:

1. **What happened in one execution?** Follow a row in `corpus-captures.csv` to
   its canonical trace document.
2. **What physical behavior characterized one scenario state?** Use the typed
   state account and its repeat summaries.
3. **What changed between two declared states?** Use the comparison tables,
   which preserve result checks, physical domains, availability, and observed
   repeat ranges.

It is not a generic SQL benchmark, a p99 workload study, or a frozen FCM training
set. Raw trace documents remain in the source campaign shards and are referenced
by `corpus-captures.csv`; they are not copied here.

## Dataset relationships

```text
campaign shard
  -> scenario state (state_id)
       -> retained capture r01 (capture_id -> canonical trace)
       -> retained capture r02 (capture_id -> canonical trace)
       -> typed account measurements
       -> candidate regime features

declared comparison (comparison_id)
  -> before_state_id
  -> after_state_id
  -> result contract + ranked physical changes
```

Identifiers are stable only inside this generated dataset. Join captures,
measurements, features, and eligibility decisions through `state_id`. Join a diff
to its endpoints through `before_state_id` and `after_state_id`.

## Units of analysis

- **Scenario state:** primary analytical unit; `{summary['scenario_state_count']}` rows.
- **Capture:** one separately recorded execution; `{quality['retained_capture_count']}` rows.
- **Comparison:** one declared before/after relation; `{summary['comparison_count']}` rows.
- **Measurement row:** one typed accounting measure summarized across a state's
  retained captures.
- **Feature row:** one provisional derived coordinate summarized across a state's
  retained captures.

The two captures of a state are repeat controls. They estimate within-state
variation and must not be treated as independent regime samples. Neither capture
is automatically discarded as a cache warm-up run. Therefore this corpus has at
most `{summary['scenario_state_count']}` state-level regime observations, not
`{quality['retained_capture_count']}` independent observations.

## Inclusion and quality

- `{quality['distributed_trace_eligible_capture_count']}` captures have complete
  distributed trace evidence.
- `{quality['distributed_account_eligible_state_count']}` states are eligible for
  complete distributed accounting.
- `{quality['regime_complete_case_eligible_state_count']}` states contain every
  current candidate regime feature.
- `{quality['exact_result_repeat_stable_state_count']}` states have the same exact
  result hash in both captures. A hash difference is reported, not automatically
  interpreted as semantic inequality.

Use `corpus-state-eligibility.csv` before selecting rows. Missing measurements are
empty and explicitly classified in `corpus-state-features.csv`; no missing value is
converted to zero.

The main inclusion flags answer different questions:

| Flag | Meaning |
| --- | --- |
| `distributed_trace_eligible` | One capture has complete validated distributed evidence |
| `distributed_account_eligible` | Every required capture of a state supports complete distributed accounting |
| `regime_complete_case_eligible` | The state also contains every current candidate feature |
| `exact_result_repeat_stable` | Retained captures have one exact result hash; this is stricter than semantic equivalence with a numerical tolerance |

An ineligible row remains in the dataset with a reason code. This preserves
negative controls and collector limitations without silently weakening a later
analysis cohort.

## Main files

| File | Unit | Purpose |
| --- | --- | --- |
| `corpus-captures.csv` | capture | Run, result, trace checksum and eligibility provenance |
| `corpus-state-summary.csv` | state | Compact state identity and runtime range |
| `corpus-account-index.jsonl` | state | Typed account and candidate feature summaries |
| `corpus-account-measurements.csv` | state x measurement | Accounting values and repeat span |
| `corpus-state-features.csv` | state x feature | Feature availability, value and repeat stability |
| `corpus-state-feature-matrix.csv` | state | Wide candidate matrix without imputation |
| `corpus-state-eligibility.csv` | state | Explicit inclusion decisions and reasons |
| `corpus-cohort-diffs.jsonl` | comparison | Detailed repeated-state accounting diff |
| `corpus-diff-changes.csv` | changed measurement | Ranked physical and timing changes |
| `corpus-repeat-controls.csv` | state | Within-state variation without inventing an intervention |
| `dataset-manifest.json` | dataset | Identity, source analyses, policy, counts and checksums |
| `DATA_DICTIONARY.md` | documentation | Column, measurement, feature, missing-value, and aggregation semantics |
| `SHA256SUMS` | file | Integrity hashes for compact dataset files |

`corpus-account-index.jsonl` and `corpus-cohort-diffs.jsonl` preserve nested typed
objects. CSV files are analysis-oriented projections; they do not replace the
canonical trace documents.

## Recommended entry points

| Goal | Start with | Required gate |
| --- | --- | --- |
| Inspect a concrete execution | `corpus-captures.csv` | `distributed_trace_eligible = 1` when complete distributed evidence is required |
| Report an execution account | `corpus-account-measurements.csv` | join `corpus-state-eligibility.csv`; retain units and availability |
| Compare an intervention | `corpus-diff-summary.csv` then `corpus-diff-changes.csv` | require the intended `logical_question_id` and passed result check |
| Study repeat noise | `corpus-repeat-controls.csv` | no intervention interpretation |
| Build a provisional regime matrix | `corpus-state-feature-matrix.csv` | `regime_complete_case_eligible = 1`, or use an explicitly documented missing-data method |
| Open raw evidence | `corpus-captures.csv.trace_document_ref` | resolve relative to this directory |

## Interpretation rules

1. **Do not add unlike ledgers.** Wall-clock milliseconds, accumulated backend
   work, rows, bytes, blocks, counts, and distributions have different aggregation
   laws.
2. **Do not sum inclusive plan-node times into a wall-clock budget.** Parent
   timings include descendants and distributed branches can overlap.
3. **Do not mix byte boundaries.** Region-to-GAC bytes are observed FDW TCP
   application-stream bytes. Worker-to-region bytes are Citus result-field payload.
   Repartition bytes describe materialized transfer batches. These values answer
   different questions and are not interchangeable.
4. **Do not infer zero from absence.** Empty values mean unavailable or partial
   evidence unless a corresponding status explicitly establishes an observed zero.
5. **Do not call a runtime delta causal.** The diff reports co-occurring physical
   and timing changes. With two captures, median, MAD, minimum, maximum, and range
   overlap are descriptive repeat evidence, not confidence intervals.
6. **Do not interpret morphology as performance.** A mechanism-set change records
   repartition, pushdown, aggregation, or another structural transition; it does
   not by itself establish improvement or regression.

## Provenance and integrity

`dataset-manifest.json` is the dataset identity record. It contains source shard
analysis checksums, row counts, quality counts, inclusion policy, and checksums of
the compact files. `SHA256SUMS` provides a conventional integrity list.

`trace_sha256` in `corpus-captures.csv` is the collector-recorded checksum of the
canonical trace before optional storage compaction. `trace_document_ref` can point
to a plain JSON or gzip-compressed trace. The compact dataset audit validates the
reference but deliberately does not decompress and rehash all raw traces.

Transient controller retries, failed orchestration attempts and their logs are
operational records, not analytical samples. A later successful capture occupies
the intended state/repetition slot; it does not create an additional row.

## Validation

Run from the Citracer repository:

```bash
PYTHONPATH=src python3 scripts/audit_analysis_dataset.py /path/to/merged-analysis
```

The audit verifies compact-file checksums and row counts, dataset identity,
unique IDs, capture-to-state references, eligibility coverage, finite feature
values, quality totals, and all retained trace references.

## Reporting this dataset

When citing a result, report the `dataset_id` from `dataset-manifest.json`, the
relevant `state_id` or `comparison_id`, the analysis unit, the eligibility filter,
and whether the value is observed, derived, or a repeat summary. This is sufficient
to recover the compact row and then follow it to the canonical trace evidence.
"""
    path.write_text(content, encoding="utf-8")


def write_data_dictionary(
    path: Path,
    measurement_contract: dict[str, str],
    feature_contract: dict[str, Any],
) -> None:
    measurement_descriptions = {
        "end_to_end_ms": (
            "Observed root query elapsed time. It is a wall-clock outcome and is "
            "not additive with task or operator times."
        ),
        "region_to_gac_rows": (
            "Loop-aware rows emitted by GAC Foreign Scan operators across the "
            "region-to-GAC boundary."
        ),
        "region_to_gac_payload_bytes": (
            "Observed FDW TCP application-stream bytes received by GAC. Includes "
            "PostgreSQL protocol and TLS framing; excludes IP/TCP headers."
        ),
        "worker_to_region_payload_bytes": (
            "Sum of Citus task result-field payload bytes returned from workers to "
            "regional coordinators. Not the same byte boundary as FDW TCP bytes."
        ),
        "repartition_transfer_bytes": (
            "Observed source-to-target materialized bytes per complete repartition "
            "fetch batch. Mechanism-specific and legitimately unavailable when no "
            "repartition stage exists."
        ),
        "max_statement_temp_written_blocks": (
            "Largest root-level Temp Written Blocks value among reconstructed "
            "statements. A maximum, not a sum over an operator tree."
        ),
        "spill_operator_count": (
            "Count of operators carrying direct spill signals such as temporary "
            "blocks, external sort, or multi-batch hash."
        ),
        "worker_input_rows_isf": (
            "Worker input-row imbalance factor max/mean. Describes concentration "
            "and is not a CPU-utilization measure."
        ),
        "worker_duration_max_to_p50": (
            "Longest observed worker duration divided by worker p50 duration. "
            "Timing-sensitive straggler context."
        ),
        "regional_mean_concurrency": (
            "Accumulated aligned regional statement interval duration divided by "
            "their occupied interval union. Describes observed overlap, not CPU use."
        ),
    }
    measurement_rows = "\n".join(
        "| `{}` | `{}` | {} |".format(
            metric_id,
            account_path,
            measurement_descriptions.get(
                metric_id,
                "Typed state-level accounting measurement defined by the source contract.",
            ),
        )
        for metric_id, account_path in measurement_contract.items()
    )
    feature_rows = "\n".join(
        "| `{}` | {} | `{}` | `{}` | {} |".format(
            feature_id,
            contract.get("label") or feature_id,
            contract.get("unit") or "",
            contract.get("transform") or "identity",
            ", ".join(
                f"`{metric_id}`"
                for metric_id in contract.get("source_metric_ids", [])
            ),
        )
        for feature_id, contract in feature_contract.items()
    )
    content = f"""# Citracer analysis dataset: data dictionary

This document defines how to join and interpret the compact files next to it.
The canonical trace schema remains the source for operator-level evidence; this
dictionary covers the corpus-level projections.

## Common identifiers

| Column | Definition |
| --- | --- |
| `campaign_id` | Source campaign shard. It prevents local execution IDs from colliding across shards. |
| `execution_id` | Scenario-state identifier declared inside one campaign shard. |
| `state_id` | Dataset-wide key: `campaign_id:execution_id`. Primary join key for state tables. |
| `capture_id` | Dataset-wide concrete capture key: `state_id:rNN`. |
| `run_id` | Controller identity of one concrete execution. Do not use SQL hash as a run identity. |
| `logical_question_id` | Logical result/question shared by SQL variants intended to remain comparable. |
| `query_variant_id` | Concrete SQL or physical-mechanism formulation. |
| `comparison_id` | Dataset-wide declared before/after relation. |
| `dataset_snapshot_id` | Identity of the loaded data state used by the run. |

## Repetition statistics

Each state has separately retained captures. Numeric state summaries use:

| Column | Definition |
| --- | --- |
| `observed` | Captures that supplied a valid value for this measure. |
| `expected` | Captures expected for the state. |
| `median` | Median over observed capture values. With two values, their arithmetic midpoint. |
| `mad` | Median absolute deviation from the state median. Descriptive repeat spread, not a confidence interval. |
| `minimum`, `maximum` | Observed repeat range. |
| `relative_span` | `(maximum - minimum) / abs(median)`; when median is zero, the absolute span is retained. |
| `availability` | `complete` when `observed = expected > 0`; `partial` when some but not all values exist; otherwise `unavailable`. |

## Capture table

`corpus-captures.csv` has one row per final retained execution.

| Column group | Important columns | Meaning |
| --- | --- | --- |
| Identity | `capture_id`, `state_id`, `repetition`, `run_id` | Concrete execution and its state slot |
| Execution | `execution_status`, `timed_out`, `duration_ms`, timestamps | SQL execution outcome |
| Result | `result_sha256`, row count, size, semantics, type signature | Exact result contract evidence |
| Trace | validation status, completeness, schema, checksum, reference, storage | Canonical trace provenance |
| Inputs | SQL reference/checksum, session settings | Reproducible query and effective session context |
| Inclusion | `distributed_trace_eligible`, `eligibility_reasons` | Complete distributed-evidence decision |

`trace_document_ref` is relative to the merged dataset directory and may resolve
outside it into a source shard. `trace_storage` is `plain` or `gzip`.

## State and account tables

`corpus-state-summary.csv` is the compact state inventory. It records state
identity, labels, mechanism/scopes, repetition count, complete trace count,
mechanism-set variants, and runtime range.

`corpus-account-index.jsonl` contains the nested typed account for each state.
`corpus-account-measurements.csv` is its long-form analytical projection with one
row per state and candidate measurement.

| Measurement | Account path | Semantics |
| --- | --- | --- |
{measurement_rows}

The `domain` and `path` columns identify the source ledger. `unit` must be retained
when comparing or aggregating values. A path does not imply that two measures in
the same broad domain are additive.

## Candidate regime features

`corpus-state-features.csv` has one row per state and candidate feature. The wide
`corpus-state-feature-matrix.csv` contains the state median values without
imputation. These are candidate coordinates, not a frozen FCM model.

| Feature | Meaning | Unit | Suggested transform | Source metrics |
| --- | --- | --- | --- | --- |
{feature_rows}

The matrix stores untransformed medians. A later model must record feature
selection, transformation, scaling parameters, missing-data policy, and fitted
model version separately.

## Eligibility table

`corpus-state-eligibility.csv` centralizes filtering decisions:

| Column | Definition |
| --- | --- |
| `distributed_account_eligible` | All expected captures are complete, use one dataset snapshot, and preserve one mechanism set. |
| `regime_complete_case_eligible` | Distributed accounting is eligible and every current candidate feature is complete. |
| `exact_result_repeat_stable` | Exactly one non-empty result hash appears across captures. |
| `morphology_stable` | Exactly one normalized mechanism set appears across captures. |
| `*_exclusion_reasons` | Pipe-separated machine-readable reason codes. |
| `missing_candidate_feature_ids` | Pipe-separated feature IDs; empty means none missing. |
| `all_declared_comparisons_result_checked` | Every declared comparison touching this state has a passed result check. |

Exact result-hash stability is a quality fact, not an automatic tolerance policy.
Floating-point aggregates can differ in low-order digits while preserving row and
type contracts; any tolerance must be declared by the analysis using the dataset.

## Diff tables

`corpus-diff-summary.csv` has one row per declared comparison.
`corpus-diff-changes.csv` has one row per changed measurement or normalized
mechanism set.

| Column | Definition |
| --- | --- |
| `before_state_id`, `after_state_id` | Exact state endpoints. |
| `result_check_status` | Result-contract outcome, independent of performance. |
| `morphology_changed` | Normalized mechanism set differs between endpoints. |
| `review_rank` | Deterministic review order inside one comparison; not severity. |
| `physical_domain` | Morphology, dataflow, materialization, distribution, structure, or timing/scheduling. |
| `presentation_group` | Separates repeat-supported physical changes, observed variation, timing context, and availability changes. |
| `repeat_support` | Whether repeat evidence supports a stable endpoint difference. |
| `observed_ranges_overlap` | Descriptive overlap of the two observed repeat ranges; not a hypothesis test. |
| `measurement_kind` | How the measure was obtained, such as observed or derived. |
| `aggregation_law` | Rule such as maximum, distribution, set comparison, or nonadditive. |

Diff rows describe co-occurring changes. They do not allocate a percentage of
runtime change to one physical measure and do not prove causality.

## Missing values and zeros

- Empty numeric cell: value unavailable for that state/capture under the stated
  evidence contract.
- `availability = partial`: some expected repetitions have a value.
- Observed numeric zero: evidence explicitly established zero.
- `not_applicable` in nested accounts: the mechanism does not apply, for example
  no repartition stage. This is distinct from unsupported or missing evidence.
- Reason codes are analysis inputs and must not be discarded before cohort
  selection.

## Byte boundaries

| Boundary | Dataset measure | Byte semantics |
| --- | --- | --- |
| Worker -> regional coordinator | `worker_to_region_payload_bytes` | Citus/libpq result-field payload; excludes protocol/TCP/TLS overhead |
| Regional coordinator -> GAC | `region_to_gac_payload_bytes` | TCP application stream observed around FDW fetches; includes PostgreSQL protocol/TLS framing, excludes IP/TCP headers |
| Repartition source -> target | `repartition_transfer_bytes` | Exact materialized fetch-batch bytes; a batch is not divided heuristically among fragments |

These measures must not be summed into one homogeneous network total unless the
analysis explicitly defines the intended boundaries and avoids double counting.
"""
    path.write_text(content, encoding="utf-8")


def write_sha256sums(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(f"{record['sha256']}  {record['path']}\n" for record in records),
        encoding="utf-8",
    )


def csv_row_count(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as handle:
        return sum(1 for _row in csv.DictReader(handle))


def build_account_measurement_rows(
    states: list[dict[str, Any]], measurement_contract: dict[str, str]
) -> list[dict[str, Any]]:
    rows = []
    for state in states:
        measurements = state.get("candidate_measurements") or {}
        for measurement, path in measurement_contract.items():
            value = measurements.get(measurement) or {}
            rows.append(
                {
                    "state_id": state.get("state_id"),
                    "campaign_id": state.get("campaign_id"),
                    "execution_id": state.get("execution_id"),
                    "logical_question_id": state.get("logical_question_id"),
                    "query_variant_id": state.get("query_variant_id"),
                    "required_state": state.get("required_state"),
                    "measurement": measurement,
                    "domain": str(path).split(".", 1)[0],
                    "path": path,
                    "unit": value.get("unit"),
                    "observed": value.get("observed", 0),
                    "expected": value.get("expected", 0),
                    "median": value.get("median"),
                    "minimum": value.get("minimum"),
                    "maximum": value.get("maximum"),
                    "mad": value.get("mad"),
                    "relative_span": summary_relative_span(value),
                }
            )
    return rows


def build_measurement_summary_rows(
    states: list[dict[str, Any]], measurement_contract: dict[str, str]
) -> list[dict[str, Any]]:
    rows = []
    for measurement, path in measurement_contract.items():
        observed_total = 0
        expected_total = 0
        complete_states = 0
        spans = []
        units = set()
        for state in states:
            summary = (state.get("candidate_measurements") or {}).get(measurement) or {}
            observed = int(summary.get("observed") or 0)
            expected = int(summary.get("expected") or 0)
            observed_total += observed
            expected_total += expected
            if summary.get("unit"):
                units.add(str(summary["unit"]))
            if expected == 0 or observed != expected:
                continue
            complete_states += 1
            span = summary_relative_span(summary)
            if span is not None:
                spans.append(span)
        rows.append(
            {
                "measurement": measurement,
                "domain": str(path).split(".", 1)[0],
                "path": path,
                "unit": "|".join(sorted(units)),
                "trace_observed": observed_total,
                "trace_expected": expected_total,
                "trace_coverage": (
                    observed_total / expected_total if expected_total else None
                ),
                "complete_states": complete_states,
                "state_count": len(states),
                "state_coverage": complete_states / len(states) if states else None,
                "median_within_state_relative_span": (
                    float(median(spans)) if spans else None
                ),
                "max_within_state_relative_span": max(spans) if spans else None,
            }
        )
    return rows


def build_same_state_control_rows(
    state_rows: list[dict[str, Any]], account_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    state_by_id = {str(row["state_id"]): row for row in state_rows}
    rows = []
    for account in account_rows:
        state_id = str(account["state_id"])
        measurements = account.get("candidate_measurements") or {}
        non_runtime_spans = [
            (name, summary_relative_span(value))
            for name, value in measurements.items()
            if name != "end_to_end_ms" and isinstance(value, dict)
        ]
        non_runtime_spans = [
            (name, span) for name, span in non_runtime_spans if span is not None
        ]
        largest = max(non_runtime_spans, key=lambda item: item[1], default=(None, None))
        state = state_by_id.get(state_id, {})
        rows.append(
            {
                "state_id": state_id,
                "campaign_id": account.get("campaign_id"),
                "execution_id": account.get("execution_id"),
                "logical_question_id": account.get("logical_question_id"),
                "query_variant_id": account.get("query_variant_id"),
                "repetition_count": account.get("repetition_count"),
                "morphology_stable": int(
                    str(state.get("morphology_variant_count") or "0") == "1"
                ),
                "runtime_relative_span": summary_relative_span(
                    measurements.get("end_to_end_ms") or {}
                ),
                "largest_non_runtime_span_measurement": largest[0],
                "largest_non_runtime_relative_span": largest[1],
            }
        )
    return rows


def build_diff_change_rows(
    comparisons: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    for comparison in comparisons:
        morphology = comparison.get("morphology") or {}
        rank_offset = 0
        if morphology.get("changed"):
            rank_offset = 1
            rows.append(
                {
                    "comparison_id": comparison.get("comparison_id"),
                    "campaign_id": comparison.get("campaign_id"),
                    "logical_question_id": comparison.get("logical_question_id"),
                    "before_state_id": comparison.get("before_state_id"),
                    "after_state_id": comparison.get("after_state_id"),
                    "result_check_status": comparison.get("result_check_status"),
                    "morphology_changed": True,
                    "measurement": "execution_morphology",
                    "review_rank": 1,
                    "domain": "morphology",
                    "physical_domain": "morphology",
                    "presentation_group": morphology.get("presentation_group"),
                    "repeat_support": morphology.get("repeat_support"),
                    "status": "comparable",
                    "change_kind": "changed",
                    "before_value": "|".join(
                        morphology.get("before_mechanisms") or []
                    ),
                    "after_value": "|".join(
                        morphology.get("after_mechanisms") or []
                    ),
                    "observed_ranges_overlap": None,
                    "unit": "mechanism_set",
                    "measurement_kind": "derived",
                    "aggregation_law": "set_comparison",
                }
            )
        for review_rank, change in enumerate(
            comparison.get("candidate_changes") or [], start=1 + rank_offset
        ):
            if not isinstance(change, dict):
                continue
            overlap = change.get("observed_range_overlap")
            overlap = overlap if isinstance(overlap, dict) else {}
            definition = change.get("measurement_definition")
            definition = definition if isinstance(definition, dict) else {}
            before_summary = change.get("before_observed_summary")
            before_summary = before_summary if isinstance(before_summary, dict) else {}
            after_summary = change.get("after_observed_summary")
            after_summary = after_summary if isinstance(after_summary, dict) else {}
            rows.append(
                {
                    "comparison_id": comparison.get("comparison_id"),
                    "campaign_id": comparison.get("campaign_id"),
                    "logical_question_id": comparison.get("logical_question_id"),
                    "before_state_id": comparison.get("before_state_id"),
                    "after_state_id": comparison.get("after_state_id"),
                    "result_check_status": comparison.get("result_check_status"),
                    "morphology_changed": comparison.get("morphology_changed"),
                    "measurement": change.get("measurement"),
                    "review_rank": review_rank,
                    "domain": str(change.get("path") or "").split(".", 1)[0],
                    "physical_domain": change.get("physical_domain"),
                    "presentation_group": change.get("presentation_group"),
                    "repeat_support": change.get("repeat_support"),
                    "status": change.get("status"),
                    "change_kind": change.get("change_kind"),
                    "before_median": change.get("before_median"),
                    "after_median": change.get("after_median"),
                    "before_mad": before_summary.get("mad"),
                    "before_minimum": before_summary.get("minimum"),
                    "before_maximum": before_summary.get("maximum"),
                    "after_mad": after_summary.get("mad"),
                    "after_minimum": after_summary.get("minimum"),
                    "after_maximum": after_summary.get("maximum"),
                    "observed_ranges_overlap": overlap.get("overlaps"),
                    "before_range": json.dumps(overlap.get("before_range")),
                    "after_range": json.dumps(overlap.get("after_range")),
                    "unit": definition.get("unit"),
                    "measurement_kind": definition.get("measurement_kind"),
                    "aggregation_law": definition.get("aggregation_law"),
                }
            )
    return rows


def enrich_change_review(
    comparisons: list[dict[str, Any]], accounts: list[dict[str, Any]]
) -> None:
    accounts_by_state = {str(item.get("state_id")): item for item in accounts}
    for comparison in comparisons:
        before_account = accounts_by_state.get(str(comparison.get("before_state_id")), {})
        after_account = accounts_by_state.get(str(comparison.get("after_state_id")), {})
        invariants = comparison.get("structural_invariants") or {}
        state_consistency = bool(
            (invariants.get("before") or {}).get("all_consistent")
            and (invariants.get("after") or {}).get("all_consistent")
        )
        group_counts: dict[str, int] = {}
        for change in comparison.get("candidate_changes") or []:
            if not isinstance(change, dict):
                continue
            measurement = str(change.get("measurement") or "")
            path = str(change.get("path") or "")
            before_summary = (before_account.get("candidate_measurements") or {}).get(
                measurement
            )
            after_summary = (after_account.get("candidate_measurements") or {}).get(
                measurement
            )
            overlap = change.get("observed_range_overlap") or {}
            change_class = (
                "shift_with_disjoint_observed_ranges"
                if overlap.get("overlaps") is False
                else "shift_with_overlapping_observed_ranges"
                if overlap.get("overlaps") is True
                else ""
            )
            physical_domain = cohort_measurement_physical_domain(path)
            group, support = classify_change_review(
                physical_domain=physical_domain,
                status=str(change.get("status") or "not_comparable"),
                change_class=change_class,
                state_consistency=state_consistency,
            )
            change["physical_domain"] = physical_domain
            change["presentation_group"] = group
            change["repeat_support"] = support
            change["before_observed_summary"] = before_summary
            change["after_observed_summary"] = after_summary
            group_counts[group] = group_counts.get(group, 0) + 1

        comparison["candidate_changes"] = sorted(
            comparison.get("candidate_changes") or [],
            key=change_review_sort_key,
        )

        morphology = comparison.get("morphology") or {}
        if morphology.get("changed"):
            group = (
                "repeat_supported_physical_changes"
                if state_consistency
                else "physical_changes_with_observed_variation"
            )
            morphology["presentation_group"] = group
            morphology["repeat_support"] = (
                "consistent_within_both_states"
                if state_consistency
                else "state_morphology_varied"
            )
            group_counts[group] = group_counts.get(group, 0) + 1
        comparison["change_review_summary"] = dict(sorted(group_counts.items()))


def change_review_sort_key(change: dict[str, Any]) -> tuple[int, int, str]:
    return (
        REVIEW_GROUP_ORDER.get(str(change.get("presentation_group")), 99),
        PHYSICAL_DOMAIN_ORDER.get(str(change.get("physical_domain")), 99),
        str(change.get("measurement") or ""),
    )


def build_diff_measurement_summary_rows(
    changes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        grouped.setdefault(str(change.get("measurement") or ""), []).append(change)
    rows = []
    for measurement, values in sorted(grouped.items()):
        statuses = [str(value.get("status") or "") for value in values]
        kinds = [str(value.get("change_kind") or "") for value in values]
        rows.append(
            {
                "measurement": measurement,
                "domain": values[0].get("domain"),
                "unit": values[0].get("unit"),
                "comparison_change_count": len(values),
                "comparable_count": statuses.count("comparable"),
                "only_before_count": statuses.count("only_before"),
                "only_after_count": statuses.count("only_after"),
                "disjoint_observed_range_count": sum(
                    value.get("observed_ranges_overlap") is False for value in values
                ),
                "overlapping_observed_range_count": sum(
                    value.get("observed_ranges_overlap") is True for value in values
                ),
                "increased_count": kinds.count("increased"),
                "decreased_count": kinds.count("decreased"),
                "unchanged_count": kinds.count("unchanged"),
                "repeat_supported_physical_count": sum(
                    value.get("presentation_group")
                    == "repeat_supported_physical_changes"
                    for value in values
                ),
                "physical_variation_count": sum(
                    value.get("presentation_group")
                    == "physical_changes_with_observed_variation"
                    for value in values
                ),
                "timing_context_count": sum(
                    value.get("presentation_group")
                    == "timing_and_scheduling_context"
                    for value in values
                ),
                "availability_change_count": sum(
                    value.get("presentation_group")
                    == "availability_and_comparability"
                    for value in values
                ),
            }
        )
    return rows


def count_change_review_groups(changes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for change in changes:
        group = str(change.get("presentation_group") or "unclassified")
        counts[group] = counts.get(group, 0) + 1
    return dict(sorted(counts.items()))


def summary_relative_span(summary: dict[str, Any]) -> float | None:
    values = [summary.get(key) for key in ("minimum", "maximum", "median")]
    if not all(isinstance(value, (int, float)) for value in values):
        return None
    minimum, maximum, center = (float(value) for value in values)
    return maximum - minimum if center == 0 else (maximum - minimum) / abs(center)


def build_feature_summary_rows(
    states: list[dict[str, Any]], feature_contract: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = []
    for feature_id, contract in feature_contract.items():
        observed_total = 0
        expected_total = 0
        complete_states = 0
        spans = []
        for state in states:
            features = state.get("candidate_regime_features") or {}
            summary = features.get(feature_id) or {}
            observed = int(summary.get("observed") or 0)
            expected = int(summary.get("expected") or 0)
            observed_total += observed
            expected_total += expected
            if expected == 0 or observed != expected:
                continue
            complete_states += 1
            values = [summary.get(key) for key in ("minimum", "maximum", "median")]
            if not all(isinstance(value, (int, float)) for value in values):
                continue
            minimum, maximum, center = (float(value) for value in values)
            spans.append(
                maximum - minimum
                if center == 0
                else (maximum - minimum) / abs(center)
            )
        rows.append(
            {
                "feature": feature_id,
                "unit": contract.get("unit"),
                "transform": contract.get("transform"),
                "trace_observed": observed_total,
                "trace_expected": expected_total,
                "trace_coverage": (
                    observed_total / expected_total if expected_total else None
                ),
                "complete_states": complete_states,
                "state_count": len(states),
                "state_coverage": complete_states / len(states) if states else None,
                "states_with_span": len(spans),
                "median_within_state_relative_span": (
                    float(median(spans)) if spans else None
                ),
                "max_within_state_relative_span": max(spans) if spans else None,
            }
        )
    return rows


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object in {path}")
    return value


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"expected JSON objects in {path}")
            rows.append(value)
    return rows


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
