from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from citracer.analysis.diff_evaluation import build_diff_evaluation
from citracer.cli import main
from citracer.core.model import TraceContractError
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class DiffEvaluationTest(unittest.TestCase):
    def test_negative_control_allows_runtime_noise_without_mechanism_change(self) -> None:
        manifest = evaluation_manifest()
        entries = {
            "repeat-control": [
                (document("b1", 25.0), {"execution_id": "b1", "state_id": "before"}),
                (document("b2", 27.0), {"execution_id": "b2", "state_id": "before"}),
                (document("a1", 29.0), {"execution_id": "a1", "state_id": "after"}),
                (document("a2", 26.0), {"execution_id": "a2", "state_id": "after"}),
            ]
        }

        result = build_diff_evaluation(manifest, entries)

        self.assertTrue(result["summary"]["passed"])
        case = result["cases"][0]
        self.assertEqual(case["status"], "passed")
        self.assertEqual(case["result_contract"]["status"], "equivalent")
        self.assertEqual(
            case["trial_diff"]["before_runtime"]["status"],
            "repeated_observations",
        )
        self.assertIn(
            "ledger_summaries",
            case["trial_diff"]["account_change_summary"],
        )
        self.assertNotIn(
            "measurements",
            case["trial_diff"]["account_change_summary"],
        )
        negative = next(
            item for item in case["findings"] if item["finding_id"] == "negative_control"
        )
        self.assertEqual(negative["status"], "passed")

    def test_manifest_rejects_undeclared_numeric_thresholds(self) -> None:
        manifest = evaluation_manifest()
        manifest["cases"][0]["expectations"]["maximum_runtime_ms"] = 50

        with self.assertRaisesRegex(TraceContractError, "unknown expectation"):
            build_diff_evaluation(manifest, {"repeat-control": []})

    def test_review_case_does_not_pass_the_audit_gate(self) -> None:
        manifest = evaluation_manifest()
        entries = {
            "repeat-control": [
                (document("before", 25.0), {"execution_id": "before"}),
                (document("after", 30.0), {"execution_id": "after"}),
            ]
        }
        for trace, _metadata in entries["repeat-control"]:
            trace["execution_state"]["result_evidence"] = {}

        result = build_diff_evaluation(manifest, entries)

        self.assertEqual(result["cases"][0]["status"], "review")
        self.assertFalse(result["summary"]["passed"])

    def test_cli_writes_only_the_three_audit_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            traces = {}
            for trace_id, duration in (("before", 25.0), ("after", 30.0)):
                path = root / f"{trace_id}.json"
                path.write_text(
                    json.dumps(document(trace_id, duration)), encoding="utf-8"
                )
                traces[trace_id] = path.name
            manifest = evaluation_manifest()
            states = manifest["cases"][0]["states"]
            states[0]["executions"] = [
                {"execution_id": "before", "trace": traces["before"]}
            ]
            states[1]["executions"] = [
                {"execution_id": "after", "trace": traces["after"]}
            ]
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            output = root / "audit"

            status = main(
                [
                    "evaluate-diff-corpus",
                    str(manifest_path),
                    "--output-dir",
                    str(output),
                ]
            )

            self.assertEqual(status, 0)
            self.assertEqual(
                sorted(path.name for path in output.iterdir()),
                ["audit.json", "summary.csv", "summary.md"],
            )
            audit = json.loads((output / "audit.json").read_text(encoding="utf-8"))
            self.assertEqual(audit["schema"], "citracer-diff-evaluation-v1")


def evaluation_manifest() -> dict:
    return {
        "schema_version": "citracer-diff-evaluation-manifest-v1",
        "evaluation_id": "negative-control-smoke",
        "label": "Negative control smoke",
        "cases": [
            {
                "case_id": "repeat-control",
                "family": "negative_control",
                "logical_question_id": "same-query",
                "states": [
                    {"state_id": "before", "executions": [{"trace": "before.json"}]},
                    {"state_id": "after", "executions": [{"trace": "after.json"}]},
                ],
                "transitions": [
                    {"from": "before", "to": "after", "declared_action": None}
                ],
                "comparison": {"from_state": "before", "to_state": "after"},
                "expectations": {
                    "trace_complete": True,
                    "result_status": "equivalent",
                    "morphology": "stable",
                    "context": "stable",
                    "reconciliation": "consistent",
                    "required_boundary_kinds": ["worker_to_region", "region_to_gac"],
                    "stable_boundary_kinds": ["worker_to_region", "region_to_gac"],
                    "negative_control": True,
                },
            }
        ],
    }


def document(trace_token: str, duration_ms: float) -> dict:
    bundle = trace_bundle()
    bundle["trace_token"] = trace_token
    bundle["regional_plans"][0]["application_name"] = f"{trace_token}-eu"
    bundle["query_timing"]["gac_duration_ms"] = duration_ms
    bundle["query_timing"]["gac_finished_at_unix"] = (
        bundle["query_timing"]["gac_started_at_unix"] + duration_ms / 1000
    )
    bundle["query_identity"] = {
        "logical_question_id": "same-query",
        "normalized_sql_hash": "same-sql",
        "query_variant_id": trace_token,
    }
    bundle["result_evidence"] = {
        "result_sha256": "same-result",
        "result_semantics": "scalar",
        "canonicalization_version": "result-canonical-v1",
        "column_type_signature": ["bigint"],
        "column_type_signature_status": "observed",
        "null_encoding": "json-null-v1",
        "hash_algorithm": "sha256",
        "verification_strength": "strong",
    }
    return build_trace_document(bundle)


if __name__ == "__main__":
    unittest.main()
