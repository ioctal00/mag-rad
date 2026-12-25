from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

from citracer.analysis.corpus_dataset import audit_analysis_dataset


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_campaign_analyses.py"


def load_module():
    spec = importlib.util.spec_from_file_location("merge_campaign_analyses", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_campaign(path: Path, execution_id: str) -> None:
    analysis = path / "analysis"
    analysis.mkdir(parents=True)
    (analysis / "analysis-summary.json").write_text(
        json.dumps(
            {
                "candidate_measurements": {
                    "end_to_end_ms": "wall_clock.end_to_end_ms"
                },
                "candidate_regime_features": {
                    "flow": {"unit": "ratio", "transform": "log1p"}
                },
                "summary": {
                    "scenario_state_count": 1,
                    "observed_capture_count": 2,
                    "complete_capture_count": 2,
                    "ready_for_larger_campaign": True,
                },
            }
        ),
        encoding="utf-8",
    )
    with (analysis / "state-summary.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["execution_id", "repetition_count", "morphology_variant_count"],
        )
        writer.writeheader()
        writer.writerow(
            {
                "execution_id": execution_id,
                "repetition_count": 2,
                "morphology_variant_count": 1,
            }
        )
    (analysis / "account-index.jsonl").write_text(
        json.dumps(
            {
                "execution_id": execution_id,
                "candidate_measurements": {
                    "end_to_end_ms": {
                        "observed": 2,
                        "expected": 2,
                        "unit": "milliseconds",
                        "minimum": 90.0,
                        "maximum": 110.0,
                        "median": 100.0,
                        "mad": 10.0,
                    }
                },
                "candidate_regime_features": {
                    "flow": {
                        "observed": 2,
                        "expected": 2,
                        "minimum": 0.9,
                        "maximum": 1.1,
                        "median": 1.0,
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with (analysis / "diff-summary.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["comparison_id", "result_check_status"],
        )
        writer.writeheader()
        writer.writerow(
            {"comparison_id": f"comparison-{execution_id}", "result_check_status": "passed"}
        )
    (analysis / "cohort-diffs.json").write_text(
        json.dumps(
            {
                "comparisons": [
                    {
                        "comparison_id": f"comparison-{execution_id}",
                        "before_execution_id": execution_id,
                        "after_execution_id": execution_id,
                        "result_check_status": "passed",
                        "candidate_changes": [
                            {
                                "measurement": "end_to_end_ms",
                                "path": "wall_clock.end_to_end_ms",
                                "status": "comparable",
                                "change_kind": "decreased",
                                "before_median": 110.0,
                                "after_median": 90.0,
                                "observed_range_overlap": {
                                    "before_range": [105.0, 115.0],
                                    "after_range": [85.0, 95.0],
                                    "overlaps": False,
                                },
                                "measurement_definition": {
                                    "unit": "milliseconds",
                                    "measurement_kind": "observed",
                                    "aggregation_law": "nonadditive",
                                },
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sql_path = path / "query.sql"
    sql_path.write_text("SELECT 1;\n", encoding="utf-8")
    for repetition, duration in ((1, 90.0), (2, 110.0)):
        capture = path / "captures" / f"repetition-{repetition:02d}"
        trace_path = (
            capture / "runs" / execution_id / "trace" / "trace-document.json"
        )
        trace_path.parent.mkdir(parents=True)
        trace_path.write_text(
            json.dumps({"schema_version": "citracer-trace-document-v5"}),
            encoding="utf-8",
        )
        (capture / "panel-result.json").write_text(
            json.dumps(
                {
                    "runs": [
                        {
                            "execution_id": execution_id,
                            "run_id": f"run-{path.name}-{execution_id}-{repetition}",
                            "dataset_snapshot_id": "dataset-1",
                            "status": "complete",
                            "evidence_status": "complete",
                            "sql_path": str(sql_path),
                            "session_settings": {},
                            "warnings": [],
                            "execution": {
                                "status": "complete",
                                "timed_out": False,
                                "duration_ms": duration,
                                "result_sha256": "result-1",
                                "result_row_count": 1,
                                "result_size_bytes": 2,
                                "result_semantics": "ordered",
                                "verification_strength": "strong",
                                "column_type_signature": "types-1",
                            },
                            "expectation_validation": {"status": "passed"},
                            "trace_validation": {
                                "status": "passed",
                                "document_id": f"trace-{repetition}",
                                "schema_version": "citracer-trace-document-v5",
                                "sha256": f"trace-sha-{repetition}",
                                "size_bytes": trace_path.stat().st_size,
                                "path": str(trace_path),
                                "validation": {
                                    "complete": True,
                                    "valid": True,
                                    "issue_count": 0,
                                },
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )


def test_merge_keeps_one_row_per_state_and_references_source_campaign(tmp_path: Path) -> None:
    module = load_module()
    first = tmp_path / "pilot"
    second = tmp_path / "expansion"
    write_campaign(first, "01")
    write_campaign(second, "31")

    summary = module.merge_campaign_analyses([first, second], tmp_path / "corpus")

    assert summary["ready"] is True
    assert summary["campaign_count"] == 2
    assert summary["scenario_state_count"] == 2
    assert summary["capture_count"] == 4
    assert summary["comparison_count"] == 2
    assert summary["result_checked_comparison_count"] == 2
    assert summary["same_state_repeat_control_count"] == 2
    assert summary["dataset_quality"] == {
        "retained_capture_count": 4,
        "distributed_trace_eligible_capture_count": 4,
        "state_count": 2,
        "state_account_available_count": 2,
        "distributed_account_eligible_state_count": 2,
        "regime_complete_case_eligible_state_count": 2,
        "exact_result_repeat_stable_state_count": 2,
    }
    assert summary["change_review_group_counts"] == {
        "timing_and_scheduling_context": 2
    }
    rows = module.read_jsonl(tmp_path / "corpus" / "corpus-account-index.jsonl")
    assert [row["state_id"] for row in rows] == ["pilot:01", "expansion:31"]
    with (tmp_path / "corpus" / "corpus-feature-summary.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        feature_rows = list(csv.DictReader(handle))
    assert feature_rows[0]["feature"] == "flow"
    assert feature_rows[0]["trace_coverage"] == "1.0"
    assert feature_rows[0]["state_coverage"] == "1.0"
    assert feature_rows[0]["median_within_state_relative_span"] == "0.20000000000000007"
    with (tmp_path / "corpus" / "corpus-measurement-summary.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        measurement_rows = list(csv.DictReader(handle))
    assert measurement_rows[0]["measurement"] == "end_to_end_ms"
    assert measurement_rows[0]["state_coverage"] == "1.0"
    with (tmp_path / "corpus" / "corpus-repeat-controls.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        control_rows = list(csv.DictReader(handle))
    assert control_rows[0]["morphology_stable"] == "1"
    assert control_rows[0]["runtime_relative_span"] == "0.2"
    with (tmp_path / "corpus" / "corpus-diff-measurement-summary.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        diff_rows = list(csv.DictReader(handle))
    assert diff_rows[0]["measurement"] == "end_to_end_ms"
    assert diff_rows[0]["disjoint_observed_range_count"] == "2"
    assert diff_rows[0]["timing_context_count"] == "2"
    with (tmp_path / "corpus" / "corpus-diff-changes.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        changes = list(csv.DictReader(handle))
    assert changes[0]["presentation_group"] == "timing_and_scheduling_context"
    assert changes[0]["physical_domain"] == "timing_and_scheduling"
    assert changes[0]["before_mad"] == "10.0"
    with (tmp_path / "corpus" / "corpus-captures.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        captures = list(csv.DictReader(handle))
    assert len(captures) == 4
    assert all(row["distributed_trace_eligible"] == "1" for row in captures)
    with (tmp_path / "corpus" / "corpus-state-features.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        state_features = list(csv.DictReader(handle))
    assert len(state_features) == 2
    assert all(row["availability"] == "complete" for row in state_features)
    with (tmp_path / "corpus" / "corpus-state-eligibility.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        eligibility = list(csv.DictReader(handle))
    assert all(row["regime_complete_case_eligible"] == "1" for row in eligibility)
    manifest = json.loads(
        (tmp_path / "corpus" / "dataset-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["schema"] == "citracer-analysis-dataset"
    assert len(manifest["dataset_id"]) == 64
    assert (tmp_path / "corpus" / "SHA256SUMS").is_file()
    readme = (tmp_path / "corpus" / "README.md").read_text(encoding="utf-8")
    dictionary = (tmp_path / "corpus" / "DATA_DICTIONARY.md").read_text(
        encoding="utf-8"
    )
    assert "Dataset relationships" in readme
    assert "Do not mix byte boundaries" in readme
    assert "end_to_end_ms" in dictionary
    assert "Candidate regime features" in dictionary
    assert any(
        item["path"] == "DATA_DICTIONARY.md" for item in manifest["files"]
    )
    audit = audit_analysis_dataset(tmp_path / "corpus")
    assert audit["valid"] is True
    assert audit["issue_count"] == 0
