from __future__ import annotations

import unittest

from citracer.core.clock import (
    CLOCK_ALIGNMENT_METHOD,
    align_timestamp,
    build_clock_alignment,
    interval_alignment,
)


def probe(
    *,
    controller: float,
    remote: float,
    uncertainty_ms: float,
) -> dict[str, object]:
    return {
        "status": "available",
        "controller_midpoint_unix": controller,
        "remote_sampled_at_unix": remote,
        "remote_minus_controller_ms": (remote - controller) * 1000.0,
        "round_trip_ms": uncertainty_ms * 2.0,
        "uncertainty_ms": uncertainty_ms,
        "sample_count": 3,
    }


class ClockAlignmentTest(unittest.TestCase):
    def test_interpolates_offset_between_bracketing_probes(self) -> None:
        alignment = build_clock_alignment(
            {
                "worker-1": probe(
                    controller=100.0,
                    remote=100.010,
                    uncertainty_ms=2.0,
                )
            },
            {
                "worker-1": probe(
                    controller=110.0,
                    remote=110.030,
                    uncertainty_ms=4.0,
                )
            },
        )["worker-1"]

        self.assertEqual(alignment["status"], "available")
        self.assertEqual(alignment["method"], CLOCK_ALIGNMENT_METHOD)
        self.assertAlmostEqual(alignment["offset_drift_ms"], 20.0, places=6)
        self.assertAlmostEqual(alignment["drift_rate_ppm"], 2000.0, places=6)

        result = align_timestamp(105.020, alignment)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["status"], "available")
        self.assertAlmostEqual(result["clock_correction_ms"], 20.0, places=4)
        self.assertAlmostEqual(result["normalized_at_unix"], 105.0, places=6)
        self.assertAlmostEqual(result["interpolation_fraction"], 0.5, places=4)

    def test_compact_interval_transform_aligns_activity_samples(self) -> None:
        node_alignment = build_clock_alignment(
            {"worker-1": probe(controller=100.0, remote=100.010, uncertainty_ms=1.0)},
            {"worker-1": probe(controller=110.0, remote=110.030, uncertainty_ms=2.0)},
        )["worker-1"]
        compact = interval_alignment(102.014, 108.026, node_alignment)

        sample = align_timestamp(105.020, compact)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertAlmostEqual(sample["normalized_at_unix"], 105.0, places=6)
        self.assertEqual(sample["status"], "available")

    def test_marks_out_of_bracket_timestamp_as_partial(self) -> None:
        alignment = build_clock_alignment(
            {"node": probe(controller=100.0, remote=100.010, uncertainty_ms=1.0)},
            {"node": probe(controller=110.0, remote=110.030, uncertainty_ms=2.0)},
        )["node"]

        result = align_timestamp(99.0, alignment)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["extrapolated"])
        self.assertGreater(result["uncertainty_ms"], 2.0)

    def test_falls_back_to_single_start_probe(self) -> None:
        alignment = build_clock_alignment(
            {"node": probe(controller=100.0, remote=100.010, uncertainty_ms=1.5)},
            {},
        )["node"]

        self.assertEqual(alignment["status"], "partial")
        self.assertEqual(alignment["method"], "single_clock_probe")
        result = align_timestamp(105.010, alignment)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertAlmostEqual(result["normalized_at_unix"], 105.0, places=6)


if __name__ == "__main__":
    unittest.main()
