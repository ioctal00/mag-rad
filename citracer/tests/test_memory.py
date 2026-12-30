from __future__ import annotations

import unittest

from citracer.trace.document import build_trace_document
from citracer.comparison.memory import build_episode_memory, retrieve_experiences
from citracer.core.model import TraceContractError
from citracer.comparison.trace_diff import build_trace_diff_result
from tests.fixtures import trace_bundle


def transition_manifest() -> dict[str, object]:
    return {
        "logical_question_id": "tenant-count",
        "declared_at": "2026-08-14T09:00:00Z",
        "declared_action": {
            "action_id": "regional-aggregation",
            "label": "Move partial aggregation to the region",
            "declared_type": "sql_rewrite",
        },
        "result_contract": {
            "status": "equivalent",
            "rule": "multiset_sha256",
            "before_signature": "abc",
            "after_signature": "abc",
        },
    }


def documented_bundle(
    token: str,
    sql_hash: str,
    *,
    logical_question_id: str = "tenant-count",
    task_rows: tuple[int, int] = (100, 100),
) -> dict[str, object]:
    value = trace_bundle(task_rows=task_rows)
    value["trace_token"] = token
    value["regional_plans"][0]["application_name"] = f"{token}-eu"
    value["execution_context"] = {
        "query_identity": {
            "normalized_sql_hash": sql_hash,
            "logical_question_id": logical_question_id,
        },
        "dataset": {"snapshot_id": "dataset-a"},
        "topology": {"logical_regions": ["eu"]},
        "versions": {"postgresql": "18", "citus": "13"},
    }
    return value


class EpisodeMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.before = build_trace_document(documented_bundle("before", "sql-a"))
        after_bundle = documented_bundle("after", "sql-b", task_rows=(50, 50))
        after_bundle["gac_plan"]["Plan"]["Actual Total Time"] = 12.5
        self.after = build_trace_document(after_bundle)
        self.diff = build_trace_diff_result(
            self.before, self.after, transition_manifest()
        )
        self.memory = build_episode_memory(
            [(self.diff, self.before, self.after, {"case_id": "case-1"})]
        )

    def test_memory_retains_the_complete_measured_episode(self) -> None:
        entry = self.memory["entries"][0]

        self.assertEqual(self.memory["entry_count"], 1)
        self.assertEqual(entry["pre_state"]["query_identity"]["normalized_sql_hash"], "sql-a")
        self.assertEqual(entry["post_state"]["query_identity"]["normalized_sql_hash"], "sql-b")
        self.assertEqual(entry["action"]["action_id"], "regional-aggregation")
        self.assertEqual(
            entry["measured_transition"]["runtime_outcome"]["direction"], "faster"
        )

    def test_same_sql_is_selected_before_declared_question_and_structure(self) -> None:
        current = build_trace_document(documented_bundle("current", "sql-a"))

        result = retrieve_experiences(current, self.memory)

        self.assertEqual(result["selected_tier"], "same_normalized_sql")
        self.assertFalse(result["abstained"])
        neighbor = result["tiers"][0]["neighbors"][0]
        self.assertEqual(neighbor["action"]["action_id"], "regional-aggregation")
        self.assertIn("actual_transition", neighbor)
        self.assertFalse(
            result["interpretation"]["physical_similarity_guarantees_same_action_response"]
        )

    def test_declared_question_connects_different_sql_variants(self) -> None:
        current = build_trace_document(documented_bundle("current", "sql-new"))

        result = retrieve_experiences(current, self.memory)

        self.assertEqual(result["selected_tier"], "same_logical_question_id")

    def test_future_episode_is_excluded_from_temporal_replay(self) -> None:
        current = build_trace_document(documented_bundle("current", "sql-a"))

        result = retrieve_experiences(
            current, self.memory, as_of="2026-08-14T08:00:00Z"
        )

        self.assertTrue(result["abstained"])
        self.assertEqual(
            result["excluded_entries"][0]["temporal"]["reason"],
            "not_earlier_than_cutoff",
        )

    def test_incompatible_dataset_is_not_returned(self) -> None:
        current_bundle = documented_bundle("current", "sql-a")
        current_bundle["execution_context"]["dataset"]["snapshot_id"] = "dataset-b"
        current = build_trace_document(current_bundle)

        result = retrieve_experiences(current, self.memory)

        self.assertTrue(result["abstained"])
        self.assertEqual(
            result["excluded_entries"][0]["context"]["status"], "incompatible"
        )

    def test_unknown_context_requires_explicit_legacy_override(self) -> None:
        current = build_trace_document(trace_bundle())
        unknown_before = build_trace_document(trace_bundle())
        unknown_after_bundle = trace_bundle()
        unknown_after_bundle["trace_token"] = "unknown-after"
        unknown_after_bundle["regional_plans"][0]["application_name"] = (
            "unknown-after-eu"
        )
        unknown_after = build_trace_document(unknown_after_bundle)
        unknown_diff = build_trace_diff_result(
            unknown_before, unknown_after, transition_manifest()
        )
        memory = build_episode_memory(
            [(unknown_diff, unknown_before, unknown_after, None)]
        )

        strict = retrieve_experiences(
            current,
            memory,
            query_identity={"logical_question_id": "tenant-count"},
        )
        audit = retrieve_experiences(
            current,
            memory,
            query_identity={"logical_question_id": "tenant-count"},
            allow_unknown_context=True,
        )

        self.assertTrue(strict["abstained"])
        self.assertEqual(audit["selected_tier"], "same_logical_question_id")

    def test_numeric_regime_retrieval_requires_a_frozen_contract(self) -> None:
        current_bundle = documented_bundle("current", "", logical_question_id="different")
        current_bundle["gac_plan"]["Plan"]["Node Type"] = "Limit"
        current = build_trace_document(current_bundle)
        contract = {
            "schema_version": "citracer-regime-feature-contract-v1",
            "max_distance": 1.0,
            "minimum_feature_fraction": 1.0,
            "features": [
                {
                    "name": "disk_spill.spill_operator_count",
                    "transform": "identity",
                    "center": 0.0,
                    "scale": 1.0,
                }
            ],
        }

        result = retrieve_experiences(
            current,
            self.memory,
            feature_contract=contract,
            minimum_structural_similarity=1.0,
        )

        self.assertEqual(result["selected_tier"], "regime_similarity")
        self.assertTrue(result["tiers"][3]["neighbors"][0]["regime_distance"]["covered"])

    def test_partial_current_trace_cannot_bypass_hard_gate_with_same_sql(self) -> None:
        bundle = documented_bundle("partial-current", "sql-a")
        bundle["worker_actual_plans"].pop()
        current = build_trace_document(bundle)

        result = retrieve_experiences(current, self.memory)

        self.assertTrue(result["abstained"])
        self.assertEqual(result["hard_gate"]["current_evidence"]["status"], "partial")
        self.assertEqual(result["abstention_reason"], "current trace has insufficient evidence")

    def test_declared_topology_class_is_a_hard_gate(self) -> None:
        bundle = documented_bundle("different-topology", "sql-a")
        bundle["execution_context"]["topology"]["topology_class"] = "three-region"
        current = build_trace_document(bundle)

        result = retrieve_experiences(current, self.memory)

        self.assertTrue(result["abstained"])
        self.assertEqual(result["excluded_entries"][0]["topology"]["status"], "incompatible")

    def test_context_snapshot_supplies_topology_and_version_hard_gates(self) -> None:
        def snapshot_bundle(token: str) -> dict[str, object]:
            bundle = documented_bundle(token, "sql-a")
            context = bundle["execution_context"]
            assert isinstance(context, dict)
            context["topology"] = {
                "nodes": [
                    {
                        "node_id": "gac-1",
                        "node_role": "gac",
                        "logical_region": "eu",
                    },
                    {
                        "node_id": "eu-worker-1",
                        "node_role": "worker",
                        "logical_region": "eu",
                    },
                ]
            }
            context["versions"] = {}
            context["postgres_nodes"] = {
                "gac-1": {
                    "metadata": {
                        "server_version_num": "180004",
                        "extensions": [],
                    }
                },
                "eu-worker-1": {
                    "metadata": {
                        "server_version_num": "180004",
                        "extensions": [{"name": "citus", "version": "14.0-1"}],
                    }
                },
            }
            return bundle

        before = build_trace_document(snapshot_bundle("snapshot-before"))
        after = build_trace_document(snapshot_bundle("snapshot-after"))
        diff = build_trace_diff_result(before, after, transition_manifest())
        memory = build_episode_memory([(diff, before, after, None)])
        current = build_trace_document(snapshot_bundle("snapshot-current"))

        result = retrieve_experiences(current, memory)

        self.assertFalse(result["abstained"])
        gate = result["tiers"][0]["neighbors"][0]["context_compatibility"]
        self.assertEqual(gate["status"], "compatible")
        self.assertEqual(gate["missing_paths"], [])
        self.assertEqual(result["hard_gate"]["current_topology"]["status"], "compatible")

    def test_rejects_nonreusable_diff(self) -> None:
        value = dict(self.diff)
        value["construction_status"] = {
            **value["construction_status"],
            "status": "partial",
            "limitations": ["test_partial_trace"],
        }

        with self.assertRaisesRegex(TraceContractError, "only reusable"):
            build_episode_memory([(value, self.before, self.after, None)])


if __name__ == "__main__":
    unittest.main()
