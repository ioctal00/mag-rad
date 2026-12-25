from __future__ import annotations

import gzip
import json
from pathlib import Path

from citracer.analysis.corpus_dataset import (
    build_state_eligibility_rows,
    collect_capture_rows,
)


def write_capture(
    campaign: Path,
    repetition: int,
    *,
    evidence_status: str = "complete",
    trace_complete: bool = True,
    result_sha256: str = "same-result",
) -> None:
    capture = campaign / "captures" / f"repetition-{repetition:02d}"
    trace = capture / "runs" / "state-1" / "trace" / "trace-document.json"
    trace.parent.mkdir(parents=True)
    trace.write_text("{}\n", encoding="utf-8")
    (capture / "panel-result.json").write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "execution_id": "state-1",
                        "run_id": f"run-{repetition}",
                        "dataset_snapshot_id": "dataset-1",
                        "status": "complete",
                        "evidence_status": evidence_status,
                        "execution": {
                            "status": "complete",
                            "timed_out": False,
                            "duration_ms": 10 + repetition,
                            "result_sha256": result_sha256,
                            "column_type_signature": "types-1",
                        },
                        "trace_validation": {
                            "status": "passed",
                            "path": str(trace),
                            "sha256": f"trace-{repetition}",
                            "validation": {
                                "valid": True,
                                "complete": trace_complete,
                            },
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_partial_trace_is_retained_but_not_distributed_eligible(tmp_path: Path) -> None:
    campaign = tmp_path / "campaign"
    write_capture(
        campaign,
        1,
        evidence_status="partial",
        trace_complete=False,
    )

    rows = collect_capture_rows([campaign], tmp_path / "dataset")

    assert len(rows) == 1
    assert rows[0]["distributed_trace_eligible"] == 0
    assert rows[0]["eligibility_reasons"] == (
        "evidence_not_complete|trace_document_incomplete"
    )


def test_compacted_trace_reference_is_resolved_without_rewriting_panel(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    write_capture(campaign, 1)
    trace = (
        campaign
        / "captures"
        / "repetition-01"
        / "runs"
        / "state-1"
        / "trace"
        / "trace-document.json"
    )
    compressed = trace.with_suffix(".json.gz")
    with trace.open("rb") as source, gzip.open(compressed, "wb") as target:
        target.write(source.read())
    trace.unlink()

    rows = collect_capture_rows([campaign], tmp_path / "dataset")

    assert rows[0]["distributed_trace_eligible"] == 1
    assert rows[0]["trace_storage"] == "gzip"
    assert rows[0]["trace_document_ref"].endswith("trace-document.json.gz")


def test_state_eligibility_reports_result_hash_variation_and_missing_feature(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    write_capture(campaign, 1, result_sha256="result-a")
    write_capture(campaign, 2, result_sha256="result-b")
    captures = collect_capture_rows([campaign], tmp_path / "dataset")
    state = {
        "state_id": "campaign:state-1",
        "campaign_id": "campaign",
        "execution_id": "state-1",
        "repetition_count": 2,
        "morphology_variant_count": 1,
    }
    account = {
        **state,
        "candidate_regime_features": {
            "available": {"observed": 2, "expected": 2, "median": 1.0},
            "missing": {"observed": 0, "expected": 2},
        },
    }

    rows = build_state_eligibility_rows(
        [state],
        [account],
        captures,
        [],
        {"available": {}, "missing": {}},
    )

    assert rows[0]["distributed_account_eligible"] == 1
    assert rows[0]["exact_result_repeat_stable"] == 0
    assert rows[0]["result_hash_variant_count"] == 2
    assert rows[0]["regime_complete_case_eligible"] == 0
    assert rows[0]["missing_candidate_feature_ids"] == "missing"
