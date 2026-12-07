"""Stable vocabulary for byte measurements shared across trace projections."""

CITUS_FETCH_BATCH_BYTE_SEMANTICS = "citus_fetch_batch_materialized_bytes"
CITUS_FETCH_BATCH_BYTE_SUM_SEMANTICS = (
    "sum_of_citus_fetch_batch_materialized_bytes"
)
CITUS_FETCH_FUNCTION_RESULT_SOURCE = "function_result_scalar"
CITUS_FETCH_TARGET_FILE_SOURCE = "target_intermediate_file_stat"
CITUS_FETCH_BYTE_SOURCES = frozenset(
    {
        CITUS_FETCH_FUNCTION_RESULT_SOURCE,
        CITUS_FETCH_TARGET_FILE_SOURCE,
    }
)


def fetch_batch_source(value: object) -> str | None:
    """Return a supported fetch-byte provenance value, otherwise no source."""
    return value if isinstance(value, str) and value in CITUS_FETCH_BYTE_SOURCES else None

# Citus subplan broadcast: the coordinator streams COPY "<result_id>" FROM STDIN
# WITH (format result) to every target worker, which writes
# base/pgsql_job_cache/<user>_<initiator>_<transaction>/<result_id>.data. The
# reader-side measurement is the exact size of that target-local file. It is
# not FDW TCP traffic, not Citus task-result payload, not a repartition fetch
# batch and not the coordinator's EXPLAIN "Intermediate Data Size".
CITUS_BROADCAST_READ_OBSERVATION_KIND = "citus_broadcast_read"
CITUS_BROADCAST_READER_FILE_BYTE_SEMANTICS = (
    "citus_broadcast_result_file_bytes_at_reader"
)
CITUS_BROADCAST_WORKER_COPY_BYTE_SUM_SEMANTICS = (
    "sum_of_citus_broadcast_result_file_bytes_per_worker_copy"
)
CITUS_BROADCAST_FILE_SOURCE = "target_intermediate_file_stat"
CITUS_BROADCAST_READER_FILE_METRIC_ID = "citus.broadcast_reader_file_bytes.v1"
CITUS_BROADCAST_WORKER_COPY_METRIC_ID = "citus.broadcast_worker_copy_file_bytes.v1"
