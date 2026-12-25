from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "audit_corpus_diff_correctness.py"
SPEC = importlib.util.spec_from_file_location("audit_corpus_diff_correctness", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def test_audit_accepts_removed_measurement_without_inventing_zero(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset"
    specs = tmp_path / "specs" / "shard-001"
    dataset.mkdir()
    specs.mkdir(parents=True)
    (specs / "panel.json").write_text(json.dumps({"comparisons": [{
        "comparison_id": "pair-1", "before_execution_id": "before",
        "after_execution_id": "after", "logical_question_id": "q1",
        "declared_action": {"action_id": "remove_repartition"},
    }]}), encoding="utf-8")
    (dataset / "corpus-summary.json").write_text(
        json.dumps({"candidate_measurements": {"bytes": "dataflow.bytes"}}), encoding="utf-8"
    )
    write_csv(
        dataset / "corpus-diff-summary.csv",
        ["comparison_id", "result_check_status", "morphology_changed"],
        [{
            "comparison_id": "shard-001:pair-1",
            "result_check_status": "passed",
            "morphology_changed": "True",
        }],
    )
    write_csv(dataset / "corpus-state-eligibility.csv", ["state_id", "mechanisms"], [
        {"state_id": "shard-001:before", "mechanisms": "repartition|fdw"},
        {"state_id": "shard-001:after", "mechanisms": "fdw"},
    ])
    write_csv(dataset / "corpus-account-measurements.csv", ["state_id", "measurement", "median"], [
        {"state_id": "shard-001:before", "measurement": "bytes", "median": "128"},
        {"state_id": "shard-001:after", "measurement": "bytes", "median": ""},
    ])
    write_csv(
        dataset / "corpus-diff-changes.csv",
        ["comparison_id", "measurement", "status", "before_median", "after_median"],
        [{
            "comparison_id": "shard-001:pair-1",
            "measurement": "bytes",
            "status": "only_before",
            "before_median": "128",
            "after_median": "",
        }],
    )
    write_csv(
        dataset / "corpus-repeat-controls.csv",
        ["morphology_stable"],
        [{"morphology_stable": "1"}],
    )

    checks, _, summary = MODULE.audit(dataset, tmp_path / "specs")

    assert checks[0]["check_status"] == "passed"
    assert summary["passed_comparison_count"] == 1
    assert summary["missing_value_semantics_consistent_count"] == 1
