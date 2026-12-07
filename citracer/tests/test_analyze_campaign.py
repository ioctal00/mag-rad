from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analyze_campaign.py"


def load_module():
    spec = importlib.util.spec_from_file_location("analyze_campaign", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_result_checks_exclude_comparisons_with_unsupported_trace_expectations(
    tmp_path: Path,
) -> None:
    module = load_module()
    comparisons = [
        {
            "comparison_id": "supported",
            "before_execution_id": "a",
            "after_execution_id": "b",
        },
        {
            "comparison_id": "unsupported",
            "before_execution_id": "c",
            "after_execution_id": "d",
        },
    ]
    panel_results = [
        (
            1,
            tmp_path / "panel-result.json",
            {
                "runs": [
                    {"execution_id": "a", "expectation_validation": {"status": "passed"}},
                    {"execution_id": "b", "expectation_validation": {"status": "passed"}},
                    {"execution_id": "c", "expectation_validation": {"status": "unsupported"}},
                    {"execution_id": "d", "expectation_validation": {"status": "unsupported"}},
                ]
            },
        )
    ]

    assert module.eligible_comparison_ids_by_repetition(
        panel_results, comparisons
    ) == {1: {"supported"}}


def test_result_checks_use_durable_local_capture_signatures() -> None:
    module = load_module()
    signature = {
        "result_sha256": "same-hash",
        "result_semantics": "unordered_multiset",
        "canonicalization_version": "psql-csv-semantic-v1",
        "column_type_signature": "same-types",
        "column_type_signature_status": "observed",
        "null_encoding": "psql_null_marker_v1",
        "hash_algorithm": "sha256",
        "verification_strength": "strong",
    }
    document = {"execution_state": {"result_evidence": signature}}
    comparisons = [
        {
            "comparison_id": "pair-a",
            "before_execution_id": "before",
            "after_execution_id": "after",
            "expected_result_contract": {"same_result": True},
        }
    ]
    captures = {
        "before": [{"repetition_index": 1, "document": document}],
        "after": [{"repetition_index": 1, "document": document}],
    }

    assert module.derive_local_result_checks(comparisons, captures) == {
        "pair-a": [
            {
                "repetition_index": 1,
                "status": "passed",
                "actual_result_status": "equivalent",
                "expected_result_status": "equivalent",
                "comparison_status": "compatible_signatures_equal",
                "source": "local_capture_result_signature",
            }
        ]
    }


def test_resolves_and_reads_compacted_trace_document(tmp_path: Path) -> None:
    module = load_module()
    panel_result = tmp_path / "captures" / "repetition-01" / "panel-result.json"
    compressed = (
        panel_result.parent
        / "runs"
        / "state-a"
        / "trace"
        / "trace-document.json.gz"
    )
    compressed.parent.mkdir(parents=True)
    with gzip.open(compressed, "wt", encoding="utf-8") as handle:
        json.dump({"schema_version": "test"}, handle)

    resolved = module.resolve_trace_path({"execution_id": "state-a"}, panel_result)

    assert resolved == compressed.resolve()
    assert module.read_object(resolved)["schema_version"] == "test"


def test_partial_resume_plan_keeps_previously_recorded_states(tmp_path: Path) -> None:
    module = load_module()
    plan = tmp_path / "resolved-plan.json"
    plan.write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "action": "capture_trace",
                        "execution_id": "state-b",
                        "repetition_index": 1,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    panel_results = [
        (
            1,
            tmp_path / "panel-result.json",
            {"runs": [{"execution_id": "state-a"}, {"execution_id": "state-b"}]},
        )
    ]

    assert module.analysis_execution_ids(panel_results, plan) == {
        "state-a",
        "state-b",
    }


def test_repetition_results_take_precedence_over_direct_validation_result(
    tmp_path: Path,
) -> None:
    module = load_module()
    captures = tmp_path / "captures"
    captures.mkdir()
    (captures / "panel-result.json").write_text(
        json.dumps({"runs": [{"execution_id": "validation-only"}]}),
        encoding="utf-8",
    )
    for index in (1, 2):
        repetition = captures / f"repetition-{index:02d}"
        repetition.mkdir()
        (repetition / "panel-result.json").write_text(
            json.dumps({"runs": [{"execution_id": "state-a"}]}),
            encoding="utf-8",
        )

    results = module.discover_panel_results(tmp_path)

    assert [index for index, _, _ in results] == [1, 2]
    assert [path.parent.name for _, path, _ in results] == [
        "repetition-01",
        "repetition-02",
    ]


def test_feature_summary_reports_coverage_and_within_state_span() -> None:
    module = load_module()
    feature_id = module.CANDIDATE_REGIME_FEATURES[0].feature_id
    state_rows = [
        {
            "candidate_regime_features": {
                feature_id: {
                    "observed": 2,
                    "expected": 2,
                    "minimum": 9.0,
                    "maximum": 11.0,
                    "median": 10.0,
                }
            }
        },
        {
            "candidate_regime_features": {
                feature_id: {
                    "observed": 1,
                    "expected": 2,
                    "minimum": 4.0,
                    "maximum": 4.0,
                    "median": 4.0,
                }
            }
        },
    ]

    rows = module.build_feature_summary_rows(state_rows)
    row = next(item for item in rows if item["feature"] == feature_id)

    assert row["trace_observed"] == 3
    assert row["trace_expected"] == 4
    assert row["trace_coverage"] == 0.75
    assert row["complete_states"] == 1
    assert row["state_coverage"] == 0.5
    assert row["median_within_state_relative_span"] == 0.2


def test_candidate_changes_are_grouped_by_account_domain() -> None:
    module = load_module()
    grouped = module.candidate_changes_by_domain(
        [
            {"measurement": "end_to_end_ms"},
            {"measurement": "region_to_gac_rows"},
            {"measurement": "spill_operator_count"},
            {"measurement": "worker_input_rows_isf"},
        ]
    )

    assert [item["measurement"] for item in grouped["wall_clock"]] == [
        "end_to_end_ms"
    ]
    assert [item["measurement"] for item in grouped["dataflow"]] == [
        "region_to_gac_rows"
    ]
    assert [item["measurement"] for item in grouped["materialization"]] == [
        "spill_operator_count"
    ]
    assert [item["measurement"] for item in grouped["distribution"]] == [
        "worker_input_rows_isf"
    ]


def test_disjoint_range_projection_excludes_overlapping_runtime_noise() -> None:
    module = load_module()
    changes = [
        {
            "measurement": "end_to_end_ms",
            "observed_range_overlap": {"overlaps": True},
        },
        {
            "measurement": "region_to_gac_rows",
            "observed_range_overlap": {"overlaps": False},
        },
        {
            "measurement": "spill_operator_count",
            "observed_range_overlap": None,
        },
    ]

    assert module.candidate_changes_with_disjoint_ranges(changes) == [changes[1]]
