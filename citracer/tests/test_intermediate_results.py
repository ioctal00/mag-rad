from __future__ import annotations

import unittest

from citracer.reconstruction.intermediate_results import build_citus_intermediate_lifecycle


class CitusIntermediateLifecycleTest(unittest.TestCase):
    def test_reads_citus_call_identity_from_function_scan_plan(self) -> None:
        producer = event(
            "",
            pid=41,
            global_pid=9001,
            started=10.0,
            finished=10.2,
        )
        producer["plan"] = {
            "Plan": {
                "Node Type": "Function Scan",
                "Function Name": "worker_partition_query_result",
                "Function Call": producer_sql(
                    "repartition_300_1", "public.events_1201"
                ),
            }
        }
        fetch = event(
            "",
            pid=51,
            global_pid=9001,
            started=11.0,
            finished=11.1,
            result_observation=fetch_observation(8192),
        )
        fetch["plan"] = {
            "Plan": {
                "Node Type": "Function Scan",
                "Function Name": "fetch_intermediate_results",
                "Function Call": fetch_sql(
                    "repartition_300_1_3", "10.0.0.11"
                ),
            }
        }
        payloads = {
            "eu-worker-1": payload(
                "eu-worker-1", "worker", "eu", "10.0.0.11", [producer]
            ),
            "eu-worker-2": payload(
                "eu-worker-2", "worker", "eu", "10.0.0.12", [fetch]
            ),
        }

        lifecycle = build_citus_intermediate_lifecycle(
            payloads,
            {("eu", 9001)},
            {},
        )

        self.assertEqual(lifecycle["producer_event_count"], 1)
        self.assertEqual(lifecycle["fetch_call_count"], 1)
        self.assertEqual(lifecycle["fragment_copy_attempt_count"], 1)
        self.assertEqual(
            lifecycle["target_replica_batches"][0]["transfer_bytes"]["value"],
            8192,
        )
        self.assertEqual(
            lifecycle["target_replica_batches"][0]["transfer_bytes"]["source"],
            "target_intermediate_file_stat",
        )

    def test_aggregates_exact_producer_and_target_replica_identities(self) -> None:
        payloads = {
            "eu-worker-1": payload(
                "eu-worker-1",
                "worker",
                "eu",
                "10.0.0.11",
                [
                    event(
                        producer_sql(
                            "repartition_100_1",
                            "public.events_1201",
                        ),
                        pid=41,
                        global_pid=9001,
                        started=10.0,
                        finished=10.2,
                        result_observation=producer_observation(
                            [(3, 120, 4096), (4, 80, 2048)]
                        ),
                    ),
                    event(
                        fetch_sql("repartition_100_2_3", "10.0.0.12"),
                        pid=42,
                        global_pid=9001,
                        started=11.0,
                        finished=11.1,
                        result_observation=fetch_observation(7168),
                    ),
                    event(
                        fetch_sql("repartition_999_2_3", "10.0.0.12"),
                        pid=42,
                        global_pid=7777,
                        started=11.0,
                        finished=11.1,
                    ),
                ],
            ),
            "eu-worker-2": payload(
                "eu-worker-2",
                "worker",
                "eu",
                "10.0.0.12",
                [
                    event(
                        producer_sql(
                            "repartition_100_2",
                            "public.events_1202",
                        ),
                        pid=51,
                        global_pid=9001,
                        started=10.1,
                        finished=10.3,
                    ),
                ],
            ),
            "eu-coord-1": payload(
                "eu-coord-1",
                "coordinator",
                "eu",
                "10.0.0.10",
                [
                    event(
                        fetch_sql_many(
                            ["repartition_100_1_3", "repartition_100_1_4"],
                            "10.0.0.11",
                        ),
                        pid=61,
                        global_pid=None,
                        started=11.0,
                        finished=11.4,
                    ),
                ],
            ),
        }

        first = build_citus_intermediate_lifecycle(payloads, {("eu", 9001)}, {})
        second = build_citus_intermediate_lifecycle(payloads, {("eu", 9001)}, {})

        self.assertEqual(first, second)
        self.assertEqual(
            first["schema_version"], "citracer-citus-intermediate-lifecycle-v3"
        )
        self.assertEqual(first["result_set_count"], 1)
        self.assertEqual(first["producer_event_count"], 2)
        self.assertEqual(first["fetch_call_count"], 2)
        self.assertEqual(first["fragment_copy_attempt_count"], 3)
        self.assertEqual(first["unique_fragment_copy_count"], 3)
        self.assertEqual(first["retry_fragment_copy_count"], 0)
        result_set = first["result_sets"][0]
        self.assertEqual(result_set["result_set_id"], "repartition_100")
        self.assertEqual(result_set["input_name"], "events")
        self.assertEqual(result_set["source_partition_ids"], [1, 2])
        self.assertEqual(result_set["source_node_ids"], ["eu-worker-1", "eu-worker-2"])
        self.assertEqual(len(result_set["target_replica_batch_ids"]), 2)

        batches = first["target_replica_batches"]
        self.assertEqual(len(batches), 2)
        coordinator = next(
            item for item in batches if item["target_node_id"] == "eu-coord-1"
        )
        self.assertNotIn("destination_partition_id", coordinator)
        self.assertEqual(coordinator["destination_partition_ids"], [3, 4])
        self.assertEqual(coordinator["transfer_batch_result_count"], 2)
        self.assertEqual(coordinator["fetch_call_count"], 1)
        self.assertEqual(coordinator["source_partition_ids"], [1])
        self.assertEqual(
            coordinator["source_node_ids"],
            ["eu-worker-1"],
        )
        self.assertEqual(coordinator["target_replica"]["availability"], "complete")
        self.assertEqual(coordinator["transfer_bytes"]["availability"], "unavailable")
        self.assertFalse(
            any(item["result_set_id"] == "repartition_999" for item in batches)
        )
        fragments = first["produced_fragments"]
        self.assertEqual(
            {item["result_id"] for item in fragments},
            {
                "repartition_100_1_3",
                "repartition_100_1_4",
                "repartition_100_2_3",
            },
        )
        attempts = first["transfer_attempts"]
        self.assertEqual(len(attempts), 3)
        self.assertTrue(all(item["status"] == "completed" for item in attempts))
        self.assertTrue(all(item["attempt_ordinal_within_capture"] == 1 for item in attempts))
        self.assertTrue(all(item["retry"] is False for item in attempts))
        replicas = first["materialized_replicas"]
        self.assertEqual(len(replicas), 3)
        self.assertTrue(
            all(item["storage"]["availability"] == "unavailable" for item in replicas)
        )

        worker_batch = next(
            item for item in batches if item["target_node_id"] == "eu-worker-1"
        )
        self.assertEqual(worker_batch["transfer_bytes"]["availability"], "observed")
        self.assertEqual(worker_batch["transfer_bytes"]["value"], 7168)
        producer_fragments = {
            item["result_id"]: item for item in fragments if item["source_partition_id"] == 1
        }
        self.assertEqual(
            producer_fragments["repartition_100_1_3"]["bytes"]["value"], 4096
        )
        self.assertEqual(
            producer_fragments["repartition_100_1_4"]["rows"]["value"], 80
        )
        self.assertEqual(result_set["produced_bytes"]["availability"], "partial")
        self.assertEqual(result_set["produced_bytes"]["value"], 6144)

    def test_preserves_rows_but_not_bytes_from_normal_citus_producer_wrapper(self) -> None:
        result_id = "repartition_150_1_3"
        payloads = {
            "eu-worker-1": payload(
                "eu-worker-1",
                "worker",
                "eu",
                "10.0.0.11",
                [
                    event(
                        producer_sql("repartition_150_1", "public.events_1201"),
                        pid=41,
                        global_pid=9001,
                        started=10.0,
                        finished=10.2,
                        result_observation=producer_observation(
                            [(3, 120, None)], include_result_ids=True
                        ),
                    )
                ],
            ),
            "eu-worker-2": payload(
                "eu-worker-2",
                "worker",
                "eu",
                "10.0.0.12",
                [
                    event(
                        fetch_sql(result_id, "10.0.0.11"),
                        pid=51,
                        global_pid=9001,
                        started=11.0,
                        finished=11.1,
                        result_observation=fetch_observation(4096),
                    )
                ],
            ),
        }

        lifecycle = build_citus_intermediate_lifecycle(
            payloads,
            {("eu", 9001)},
            {},
        )

        fragment = lifecycle["produced_fragments"][0]
        assert fragment["rows"] == {
            "availability": "observed",
            "value": 120,
            "unit": "rows",
            "measurement_kind": "observed",
            "semantics": "citus_partition_file_rows",
        }
        assert fragment["bytes"]["availability"] == "unavailable"
        assert (
            fragment["bytes"]["reason_code"]
            == "producer_bytes_not_exposed_by_citus_wrapper"
        )
        assert lifecycle["result_sets"][0]["produced_bytes"]["availability"] == "unavailable"
        batch = lifecycle["target_replica_batches"][0]
        assert batch["transfer_bytes"]["availability"] == "observed"
        assert batch["transfer_bytes"]["value"] == 4096

    def test_distinguishes_fetch_retries_from_unique_fragment_copies(self) -> None:
        result_id = "repartition_200_1_3"
        payloads = {
            "eu-worker-1": payload(
                "eu-worker-1",
                "worker",
                "eu",
                "10.0.0.11",
                [
                    event(
                        producer_sql("repartition_200_1", "public.events_1201"),
                        pid=41,
                        global_pid=9001,
                        started=10.0,
                        finished=10.2,
                    )
                ],
            ),
            "eu-worker-2": payload(
                "eu-worker-2",
                "worker",
                "eu",
                "10.0.0.12",
                [
                    event(
                        fetch_sql(result_id, "10.0.0.11"),
                        pid=51,
                        global_pid=9001,
                        started=11.0,
                        finished=11.1,
                    ),
                    event(
                        fetch_sql(result_id, "10.0.0.11"),
                        pid=51,
                        global_pid=9001,
                        started=11.2,
                        finished=11.3,
                    ),
                ],
            ),
        }

        lifecycle = build_citus_intermediate_lifecycle(
            payloads,
            {("eu", 9001)},
            {},
        )

        self.assertEqual(lifecycle["fetch_call_count"], 2)
        self.assertEqual(lifecycle["fragment_copy_attempt_count"], 2)
        self.assertEqual(lifecycle["unique_fragment_copy_count"], 1)
        self.assertEqual(lifecycle["retry_fragment_copy_count"], 1)
        attempts = lifecycle["transfer_attempts"]
        self.assertEqual(
            [item["attempt_ordinal_within_capture"] for item in attempts],
            [1, 2],
        )
        self.assertEqual([item["retry"] for item in attempts], [False, True])

    def test_binds_identical_result_ids_within_their_own_region(self) -> None:
        result_id = "repartition_77_1_0"
        payloads = {
            "eu-worker-1": payload(
                "eu-worker-1",
                "worker",
                "eu",
                "10.0.1.11",
                [
                    event(
                        producer_sql("repartition_77_1", "public.events_101"),
                        pid=41,
                        global_pid=9101,
                        started=10.0,
                        finished=10.1,
                    )
                ],
            ),
            "eu-worker-2": payload(
                "eu-worker-2",
                "worker",
                "eu",
                "10.0.1.12",
                [
                    event(
                        fetch_sql(result_id, "10.0.1.11"),
                        pid=42,
                        global_pid=9101,
                        started=10.2,
                        finished=10.3,
                        result_observation=fetch_observation(1024),
                    )
                ],
            ),
            "us-worker-1": payload(
                "us-worker-1",
                "worker",
                "us",
                "10.0.2.11",
                [
                    event(
                        producer_sql("repartition_77_1", "public.events_201"),
                        pid=51,
                        global_pid=9201,
                        started=10.0,
                        finished=10.1,
                    )
                ],
            ),
            "us-worker-2": payload(
                "us-worker-2",
                "worker",
                "us",
                "10.0.2.12",
                [
                    event(
                        fetch_sql(result_id, "10.0.2.11"),
                        pid=52,
                        global_pid=9201,
                        started=10.2,
                        finished=10.3,
                        result_observation=fetch_observation(2048),
                    )
                ],
            ),
        }

        lifecycle = build_citus_intermediate_lifecycle(
            payloads,
            {("eu", 9101), ("us", 9201)},
            {},
        )

        fragments_by_id = {
            item["produced_fragment_id"]: item for item in lifecycle["produced_fragments"]
        }
        self.assertEqual(len(fragments_by_id), 2)
        for attempt in lifecycle["transfer_attempts"]:
            frag = fragments_by_id[attempt["produced_fragment_id"]]
            self.assertEqual(attempt["region"], frag["region"])


def payload(
    node_id: str,
    role: str,
    region: str,
    endpoint: str,
    documents: list[dict],
) -> dict:
    return {
        "node": {
            "node_id": node_id,
            "node_role": role,
            "logical_region": region,
            "database_endpoint": endpoint,
        },
        "plan_documents": documents,
    }


def event(
    query: str,
    *,
    pid: int,
    global_pid: int | None,
    started: float,
    finished: float,
    result_observation: dict | None = None,
) -> dict:
    return {
        "capture_role": "citus_transfer",
        "pid": pid,
        "global_pid": global_pid,
        "started_at_unix": started,
        "completed_at_unix": finished,
        "timing_source": "postgres_executor_hook_interval",
        "plan": {"Query Text": query},
        "result_observation": result_observation,
    }


def producer_observation(
    partitions: list[tuple[int, int, int | None]],
    *,
    include_result_ids: bool = False,
) -> dict:
    bytes_available = all(byte_count is not None for _, _, byte_count in partitions)
    return {
        "kind": "citus_partition_producer",
        "measurement_kind": "observed",
        "byte_semantics": "citus_intermediate_file_bytes_when_exposed",
        "bytes_availability": "observed" if bytes_available else "missing",
        "output_row_count": len(partitions),
        "dropped_partition_results": 0,
        "partitions": [
            {
                "partition_index": partition_index,
                "result_id": (
                    f"result_{partition_index}" if include_result_ids else None
                ),
                "rows_written": rows,
                "bytes_written": byte_count,
            }
            for partition_index, rows, byte_count in partitions
        ],
    }


def fetch_observation(batch_bytes: int) -> dict:
    return {
        "kind": "citus_intermediate_fetch",
        "measurement_kind": "observed",
        "byte_semantics": "citus_fetch_batch_materialized_bytes",
        "output_row_count": 1,
        "batch_bytes": batch_bytes,
        "batch_bytes_source": "target_intermediate_file_stat",
    }


def producer_sql(prefix: str, relation: str) -> str:
    return (
        "SELECT partition_index FROM worker_partition_query_result("
        f"'{prefix}', 'SELECT * FROM {relation}', 1, 'hash', ARRAY[]::text[], "
        "ARRAY[]::text[], true, true, true)"
    )


def fetch_sql(result_id: str, source_host: str) -> str:
    return fetch_sql_many([result_id], source_host)


def fetch_sql_many(result_ids: list[str], source_host: str) -> str:
    values = ", ".join(f"'{result_id}'" for result_id in result_ids)
    return (
        "SELECT bytes FROM fetch_intermediate_results("
        f"ARRAY[{values}]::text[], '{source_host}', 5432) bytes"
    )


if __name__ == "__main__":
    unittest.main()
