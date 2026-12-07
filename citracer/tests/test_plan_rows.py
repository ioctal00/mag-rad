from __future__ import annotations

import unittest

from citracer.core.plan_rows import (
    effective_rows,
    effective_rows_removed_by_filter,
    plan_row_measurement,
)


class PlanRowMeasurementTest(unittest.TestCase):
    def test_multiplies_actual_rows_by_actual_loops(self) -> None:
        measurement = plan_row_measurement(
            {"Actual Rows": 12, "Actual Loops": 4}
        )

        self.assertEqual(measurement["actual_rows_per_loop"], 12)
        self.assertEqual(measurement["actual_loops"], 4)
        self.assertEqual(measurement["effective_rows_total"], 48)
        self.assertEqual(
            measurement["effective_rows_source"],
            "explain_analyze_actual_rows_and_loops",
        )

    def test_exact_instrumentation_recovers_rounded_zero_rows_and_filters(self) -> None:
        properties = {
            "Actual Rows": 0.0,
            "Actual Loops": 1000,
            "Rows Removed by Filter": 0,
            "Citracer Exact Rows": 1,
            "Citracer Exact Loops": 1000,
            "Citracer Exact Rows Removed by Filter": 400,
        }
        measurement = plan_row_measurement(properties)

        self.assertEqual(measurement["effective_rows_total"], 1.0)
        self.assertEqual(measurement["actual_loops"], 1000.0)
        self.assertEqual(
            measurement["effective_rows_source"],
            "citracer_exact_instrumentation",
        )
        self.assertEqual(effective_rows(properties), 1.0)
        self.assertEqual(effective_rows_removed_by_filter(properties), 400.0)
        # Legacy fallback without exact counters yields rounded zero
        self.assertEqual(
            effective_rows({"Actual Rows": 0.0, "Actual Loops": 1000}), 0.0
        )
        self.assertEqual(
            effective_rows_removed_by_filter(
                {"Rows Removed by Filter": 0, "Actual Loops": 1000}
            ),
            0.0,
        )

    def test_zero_loops_produces_zero_effective_rows(self) -> None:
        self.assertEqual(effective_rows({"Actual Rows": 12, "Actual Loops": 0}), 0)

    def test_parent_summary_does_not_add_worker_details(self) -> None:
        measurement = plan_row_measurement(
            {
                "Actual Rows": 100,
                "Actual Loops": 2,
                "Workers": [
                    {"Actual Rows": 90, "Actual Loops": 1},
                    {"Actual Rows": 110, "Actual Loops": 1},
                ],
            }
        )

        self.assertEqual(measurement["effective_rows_total"], 200)
        self.assertEqual(measurement["parallel_worker_detail_count"], 2)
        self.assertEqual(measurement["parallel_detail_policy"], "parent_summary_only")


if __name__ == "__main__":
    unittest.main()
