from __future__ import annotations

import unittest

from citracer.reconstruction.stage_identity import build_citus_stage_identity


class CitusStageIdentityTest(unittest.TestCase):
    def test_runtime_measurements_do_not_change_stage_identity(self) -> None:
        first = stage_plan(actual_rows=100, actual_time=12.5)
        repeated = stage_plan(actual_rows=120, actual_time=13.1)

        first_identity = build_citus_stage_identity(
            regional_global_pid="100022",
            stage_plan=first,
            stage_record={"query_id": "880011", "nesting_level": 1},
            stage_type="repartition_materialization",
        )
        repeated_identity = build_citus_stage_identity(
            regional_global_pid="100022",
            stage_plan=repeated,
            stage_record={"query_id": "880011", "nesting_level": 1},
            stage_type="repartition_materialization",
        )

        self.assertEqual(first_identity["stage_id"], repeated_identity["stage_id"])

    def test_explicit_job_identity_separates_stages_with_the_same_shape(self) -> None:
        plan = stage_plan(actual_rows=100, actual_time=12.5)

        first = build_citus_stage_identity(
            regional_global_pid="100022",
            stage_plan=plan,
            stage_record={"job_id": "41"},
            stage_type="repartition_materialization",
        )
        second = build_citus_stage_identity(
            regional_global_pid="100022",
            stage_plan=plan,
            stage_record={"job_id": "42"},
            stage_type="repartition_materialization",
        )

        self.assertNotEqual(first["stage_id"], second["stage_id"])


def stage_plan(*, actual_rows: int, actual_time: float) -> dict:
    return {
        "Node Type": "Custom Scan",
        "Custom Plan Provider": "Citus Adaptive",
        "Actual Rows": actual_rows,
        "Actual Total Time": actual_time,
        "Distributed Query": {
            "Job": {
                "Task Count": 4,
                "Dependent Jobs": [
                    {"Map Task Count": 64, "Merge Task Count": 4}
                ],
            }
        },
    }


if __name__ == "__main__":
    unittest.main()
