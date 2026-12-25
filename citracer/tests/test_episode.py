from __future__ import annotations

import unittest

from citracer.comparison.episode import (
    build_execution_episode,
    execution_by_reference,
)
from citracer.core.model import TraceContractError
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class ExecutionEpisodeTest(unittest.TestCase):
    def test_same_sql_hash_forms_an_episode_without_declared_question(self) -> None:
        before = document("trace-before", "sql-a", "before")
        after = document("trace-after", "sql-a", "after")

        episode = build_execution_episode(
            [
                (before, {"execution_id": "before"}),
                (after, {"execution_id": "after"}),
            ]
        )

        self.assertEqual(episode["logical_question_id"], "sql:sql-a")
        self.assertEqual(episode["state_count"], 2)
        self.assertEqual(episode["execution_count"], 2)
        self.assertEqual(
            episode["transitions"][0]["from_state_id"], "before"
        )
        self.assertEqual(
            episode["transitions"][0]["to_state_id"], "after"
        )

    def test_rewritten_sql_requires_shared_logical_question(self) -> None:
        before = document("trace-before", "sql-a", "before")
        after = document("trace-after", "sql-b", "after")

        with self.assertRaisesRegex(TraceContractError, "logical_question_id"):
            build_execution_episode([(before, {}), (after, {})])

        episode = build_execution_episode(
            [(before, {}), (after, {})],
            {"logical_question_id": "same-analytical-question"},
        )
        self.assertEqual(
            episode["logical_question_id"], "same-analytical-question"
        )

    def test_manifest_action_remains_transition_context(self) -> None:
        before = document("trace-before", "sql-a", "before")
        after = document("trace-after", "sql-b", "after")

        episode = build_execution_episode(
            [
                (before, {"execution_id": "before"}),
                (after, {"execution_id": "after"}),
            ],
            {
                "logical_question_id": "tenant-count",
                "transitions": [
                    {
                        "from": "before",
                        "to": "after",
                        "declared_action": {"label": "Push aggregation to regions"},
                    }
                ],
            },
        )

        self.assertEqual(
            episode["transitions"][0]["declared_action"]["label"],
            "Push aggregation to regions",
        )
        self.assertIn("account", episode["states"][0]["executions"][0])

    def test_repeated_executions_are_grouped_into_one_state(self) -> None:
        episode = build_execution_episode(
            [
                (
                    document("trace-before-1", "sql-a", "before"),
                    {"execution_id": "b1", "state_id": "before"},
                ),
                (
                    document("trace-before-2", "sql-a", "before"),
                    {"execution_id": "b2", "state_id": "before"},
                ),
                (
                    document("trace-after-1", "sql-a", "after"),
                    {"execution_id": "a1", "state_id": "after"},
                ),
            ],
            {
                "states": [
                    {"state_id": "before", "label": "Before"},
                    {"state_id": "after", "label": "After"},
                ]
            },
        )

        self.assertEqual(episode["state_count"], 2)
        self.assertEqual(episode["states"][0]["execution_count"], 2)
        self.assertEqual(episode["states"][1]["execution_count"], 1)
        self.assertEqual(
            episode["states"][0]["executions"][1]["execution_id"], "b2"
        )

    def test_unknown_reference_does_not_match_missing_optional_fields(self) -> None:
        episode = build_execution_episode(
            [(document("trace-before", "sql-a", "before"), {})]
        )

        with self.assertRaisesRegex(TraceContractError, "matched 0 executions"):
            execution_by_reference(episode, "None")


def document(trace_token: str, sql_hash: str, variant: str):
    bundle = trace_bundle()
    bundle["trace_token"] = trace_token
    bundle["regional_plans"][0]["application_name"] = f"{trace_token}-eu"
    bundle["query_identity"] = {
        "normalized_sql_hash": sql_hash,
        "query_variant_id": variant,
    }
    return build_trace_document(bundle)


if __name__ == "__main__":
    unittest.main()
