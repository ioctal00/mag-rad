from __future__ import annotations

import unittest

from citracer.analysis.corpus_audit import (
    capability_findings,
    capability_status,
    common_pair_findings,
    effective_setting_values,
    hot_shard_findings,
    negative_control_findings,
    pair_status,
)


def complete_run(dataset_snapshot_id: str) -> dict:
    return {
        "status": "complete",
        "evidence_status": "complete",
        "dataset_snapshot_id": dataset_snapshot_id,
        "trace_validation": {
            "status": "passed",
            "validation": {"complete": True},
        },
    }


def distribution_account(*, worker_isf: float, input_rows: int) -> dict:
    return {
        "ledgers": {
            "distribution": {
                "scope_rollups": {
                    "workers": {
                        "entity_count": 2,
                        "dimensions": {
                            "input_rows": {
                                "values": {
                                    "isf": {"value": worker_isf},
                                    "sum": {"value": input_rows},
                                }
                            }
                        },
                    },
                    "shards": {"entity_count": 64},
                }
            }
        }
    }


class CorpusAuditTest(unittest.TestCase):
    def test_dataset_mismatch_makes_pair_not_comparable(self) -> None:
        comparison = {
            "result_validation": {"status": "passed"},
            "result_contract": {"status": "equivalent"},
        }

        findings = common_pair_findings(
            comparison,
            complete_run("dataset-a"),
            complete_run("dataset-b"),
            {"schema": "trace"},
            {"schema": "trace"},
        )

        self.assertEqual(pair_status(findings), "not_comparable")
        dataset = next(
            item for item in findings if item["code"] == "dataset_compatibility"
        )
        self.assertEqual(dataset["status"], "failed")

    def test_hot_shard_pair_detects_concentration_with_stable_input(self) -> None:
        findings = hot_shard_findings(
            distribution_account(worker_isf=1.0, input_rows=130_000),
            distribution_account(worker_isf=2.0, input_rows=130_000),
        )

        self.assertEqual(pair_status(findings), "ready")
        concentration = next(
            item for item in findings if item["code"] == "scoped_worker_distribution"
        )
        self.assertEqual(concentration["before"]["input_rows_isf"], 1.0)
        self.assertEqual(concentration["after"]["input_rows_isf"], 2.0)

    def test_effective_settings_respect_region_and_node_scope(self) -> None:
        document = {
            "events": [
                {
                    "node_id": "eu-worker-1",
                    "region": "eu",
                    "effective_settings": {"work_mem": {"value": "64"}},
                },
                {
                    "node_id": "us-worker-1",
                    "region": "us",
                    "effective_settings": {"work_mem": {"value": "128"}},
                },
            ]
        }

        values = effective_setting_values(
            document,
            "work_mem",
            {"region": "eu", "node_contains": "worker"},
        )

        self.assertEqual(
            values,
            [{"node": "eu-worker-1", "region": "eu", "value": "64"}],
        )

    def test_negative_control_accepts_stable_morphology_and_row_flow(self) -> None:
        account = {
            "morphology": {
                "mechanisms": ["remote_fdw"],
                "semantic_scope": "remote_fdw",
            },
            "ledgers": {
                "dataflow": {
                    "typed_boundaries": {
                        "rollups": {
                            "region_to_gac": {
                                "dimensions": {"rows": {"value": 100}}
                            }
                        }
                    }
                }
            },
        }

        findings = negative_control_findings(
            {"declared_intervention": False}, account, account
        )

        self.assertTrue(all(item["status"] == "passed" for item in findings))

    def test_legacy_missing_worker_bytes_make_capability_partial(self) -> None:
        account = {
            "morphology": {"mechanisms": ["citus_repartition"]},
            "ledgers": {
                "dataflow": {
                    "typed_boundaries": {
                        "rollups": {
                            "worker_to_worker_repartition": {
                                "record_count": 2,
                                "dimensions": {
                                    "bytes": {"coverage_status": "unsupported"}
                                },
                            },
                            "worker_to_region_repartition": {
                                "record_count": 1,
                                "dimensions": {
                                    "bytes": {"coverage_status": "complete"}
                                },
                            },
                        }
                    }
                },
                "distribution": {
                    "scope_rollups": {
                        "workers": {"entity_count": 2},
                        "relations": {"entity_count": 2},
                        "shards": {"entity_count": 64},
                    }
                },
            },
        }

        findings = capability_findings("repartition", account)

        self.assertEqual(capability_status(findings), "partial")
        worker_bytes = next(
            item
            for item in findings
            if item["code"] == "repartition_worker_fetch_byte_capability"
        )
        self.assertEqual(worker_bytes["status"], "warning")


if __name__ == "__main__":
    unittest.main()
