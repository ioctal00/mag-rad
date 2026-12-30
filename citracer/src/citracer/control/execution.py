from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import selectors
import signal
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from citracer.control.config import QueryTarget
from citracer.control.store import write_json_atomic
from citracer.core.sql import has_top_level_order_by, trace_application_name


SESSION_SETTING_NAMES = {
    "citracer.capture_buffers",
    "citracer.capture_timing",
    "citracer.capture_executor_segments",
    "work_mem",
    "lock_timeout",
    "hash_mem_multiplier",
    "temp_file_limit",
    "max_parallel_workers_per_gather",
    "jit",
    "track_io_timing",
    "enable_hashagg",
    "enable_hashjoin",
    "enable_mergejoin",
    "enable_nestloop",
    "enable_partitionwise_aggregate",
    "enable_partitionwise_join",
    "join_collapse_limit",
    "from_collapse_limit",
}

RESULT_SEMANTICS = {"ordered", "unordered_multiset", "scalar", "row_count_only"}
RESULT_CANONICALIZATION_VERSION = "psql-csv-semantic-v1"
STREAM_CANONICALIZATION_VERSION = "psql-csv-semantic-stream-v2"
# Only the total result is unbounded; an enormous record must not exhaust RAM.
STREAM_MAX_RECORD_CHARS = 8 * 1024 * 1024
STREAM_TERMINATE_GRACE_SECONDS = 0.25


@dataclass(frozen=True)
class QueryExecutionResult:
    status: str
    exit_code: int | None
    started_at_unix: float
    finished_at_unix: float
    duration_ms: float
    timed_out: bool
    result_limit_exceeded: bool
    result_path: str | None
    stderr_path: str
    result_size_bytes: int
    result_sha256: str | None
    result_line_count: int
    result_row_count: int
    result_semantics: str
    result_semantics_source: str
    canonicalization_version: str
    column_type_signature: str | None
    column_type_signature_status: str
    column_types: list[dict[str, str]]
    null_encoding: str
    hash_algorithm: str
    verification_strength: str


class PsqlQueryExecutor:
    def __init__(self, *, max_result_bytes: int) -> None:
        self.max_result_bytes = max_result_bytes

    def probe(self, target: QueryTarget, *, timeout_seconds: float = 3.0) -> dict[str, Any]:
        command = [
            *target.postgres_command,
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            *target.connection_arguments(),
            "-c",
            (
                "SELECT json_build_object("
                "'database', current_database(), "
                "'user', current_user, "
                "'server_version', current_setting('server_version'), "
                "'read_only', current_setting('default_transaction_read_only')"
                ")::text"
            ),
        ]
        started_at = time.time()
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=max(0.5, timeout_seconds),
                env={**os.environ, "PGAPPNAME": "citracer-target-probe"},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "unavailable",
                "checked_at_unix": time.time(),
                "latency_ms": (time.time() - started_at) * 1000.0,
                "reason": type(exc).__name__,
            }
        if completed.returncode != 0:
            return {
                "status": "unavailable",
                "checked_at_unix": time.time(),
                "latency_ms": (time.time() - started_at) * 1000.0,
                "reason": "connection_failed",
            }
        try:
            details = json.loads(completed.stdout.strip())
        except json.JSONDecodeError:
            details = {}
        return {
            "status": "ready",
            "checked_at_unix": time.time(),
            "latency_ms": (time.time() - started_at) * 1000.0,
            "session": details if isinstance(details, dict) else {},
        }

    def schema_catalog(
        self,
        target: QueryTarget,
        *,
        timeout_seconds: float = 5.0,
    ) -> dict[str, Any]:
        """Return a compact CodeMirror-compatible schema namespace."""
        query = """
WITH table_columns AS (
  SELECT table_schema,
         table_name,
         json_agg(column_name ORDER BY ordinal_position) AS columns
  FROM information_schema.columns
  WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
  GROUP BY table_schema, table_name
), schema_tables AS (
  SELECT table_schema,
         json_object_agg(table_name, columns ORDER BY table_name) AS tables
  FROM table_columns
  GROUP BY table_schema
)
SELECT COALESCE(
  json_object_agg(table_schema, tables ORDER BY table_schema),
  '{}'::json
)::text
FROM schema_tables
""".strip()
        command = [
            *target.postgres_command,
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            *target.connection_arguments(),
            "-c",
            query,
        ]
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=max(0.5, timeout_seconds),
            env={**os.environ, "PGAPPNAME": "citracer-schema-catalog"},
        )
        if completed.returncode != 0:
            raise ValueError("database schema catalog query failed")
        try:
            namespace = json.loads(completed.stdout.strip() or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError("database schema catalog returned invalid JSON") from exc
        if not isinstance(namespace, dict):
            raise ValueError("database schema catalog must be an object")
        return {
            "schema_version": "citracer-database-schema-catalog-v1",
            "target_id": target.target_id,
            "database": target.database,
            "namespace": namespace,
        }

    def execute(
        self,
        target: QueryTarget,
        sql: str,
        trace_id: str,
        run_dir: Path,
        *,
        timeout_seconds: float,
        session_settings: dict[str, str] | None = None,
        result_semantics: str | None = None,
    ) -> dict[str, Any]:
        execution_dir = run_dir / "execution"
        session_path = execution_dir / "session.sql"
        result_path = execution_dir / "result.csv"
        stderr_path = execution_dir / "stderr.log"
        script = session_sql(
            sql,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
            read_only=target.read_only,
            session_settings=session_settings,
        )
        session_path.write_text(script, encoding="utf-8")
        null_marker = f"__CITRACER_NULL_{hashlib.sha256(trace_id.encode()).hexdigest()[:24]}__"
        command = [
            *target.postgres_command,
            "-X",
            "-q",
            "--csv",
            "-P",
            f"null={null_marker}",
            "-v",
            "ON_ERROR_STOP=1",
            *target.connection_arguments(),
            "-c",
            script,
        ]
        result_description = self.describe_result(
            target,
            sql,
            timeout_seconds=min(timeout_seconds, 15.0),
            session_settings=session_settings,
        )
        started_at = time.time()
        if os.environ.get("CITRACER_STREAM_RESULTS") == "1":
            document = stream_query_result(
                command,
                stderr_path=stderr_path,
                started_at=started_at,
                timeout_seconds=timeout_seconds,
                trace_id=trace_id,
                sql=sql,
                declared_semantics=result_semantics,
                null_marker=null_marker,
                result_description=result_description,
            )
            write_json_atomic(execution_dir / "execution.json", document)
            return document
        timed_out = False
        result_limit_exceeded = False
        with (
            result_path.open("wb") as stdout,
            stderr_path.open("wb") as stderr,
        ):
            process = subprocess.Popen(
                command,
                stdout=stdout,
                stderr=stderr,
                env={**os.environ, "PGAPPNAME": trace_id},
                start_new_session=True,
            )
            exit_code, timed_out, result_limit_exceeded = wait_for_query_process(
                process,
                result_path=result_path,
                timeout_seconds=timeout_seconds,
                max_result_bytes=self.max_result_bytes,
            )
        finished_at = time.time()
        if result_path.stat().st_size > self.max_result_bytes:
            result_limit_exceeded = True
        payload = result_path.read_bytes()
        result_evidence = canonical_result_evidence(
            payload,
            sql=sql,
            declared_semantics=result_semantics,
            null_marker=null_marker,
            result_description=result_description,
        )
        status = (
            "timed_out"
            if timed_out
            else "result_limit_exceeded"
            if result_limit_exceeded
            else "complete"
            if exit_code == 0
            else "failed"
        )
        result = QueryExecutionResult(
            status=status,
            exit_code=exit_code,
            started_at_unix=started_at,
            finished_at_unix=finished_at,
            duration_ms=(finished_at - started_at) * 1000.0,
            timed_out=timed_out,
            result_limit_exceeded=result_limit_exceeded,
            result_path="execution/result.csv",
            stderr_path="execution/stderr.log",
            result_size_bytes=len(payload),
            result_sha256=result_evidence["result_sha256"],
            result_line_count=payload.count(b"\n"),
            result_row_count=result_evidence["result_row_count"],
            result_semantics=result_evidence["result_semantics"],
            result_semantics_source=result_evidence["result_semantics_source"],
            canonicalization_version=result_evidence["canonicalization_version"],
            column_type_signature=result_evidence["column_type_signature"],
            column_type_signature_status=result_evidence["column_type_signature_status"],
            column_types=result_evidence["column_types"],
            null_encoding=result_evidence["null_encoding"],
            hash_algorithm=result_evidence["hash_algorithm"],
            verification_strength=result_evidence["verification_strength"],
        )
        document = asdict(result)
        write_json_atomic(execution_dir / "execution.json", document)
        return document

    def describe_result(
        self,
        target: QueryTarget,
        sql: str,
        *,
        timeout_seconds: float,
        session_settings: dict[str, str] | None,
    ) -> dict[str, Any]:
        script = result_description_sql(
            sql,
            timeout_seconds=timeout_seconds,
            read_only=target.read_only,
            session_settings=session_settings,
        )
        command = [
            *target.postgres_command,
            "-X",
            "-q",
            "--csv",
            "-v",
            "ON_ERROR_STOP=1",
            *target.connection_arguments(),
        ]
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                input=script.encode("utf-8"),
                timeout=max(0.5, timeout_seconds),
                env={**os.environ, "PGAPPNAME": "citracer-result-description"},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"availability": "missing", "reason_code": type(exc).__name__}
        if completed.returncode != 0:
            return {"availability": "missing", "reason_code": "gdesc_failed"}
        try:
            rows = list(csv.reader(io.StringIO(completed.stdout.decode("utf-8"))))
        except (UnicodeDecodeError, csv.Error):
            return {"availability": "invalid", "reason_code": "gdesc_parse_failed"}
        if rows and [value.lower() for value in rows[0][:2]] == ["column", "type"]:
            rows = rows[1:]
        columns = [
            {"name": row[0], "type": row[1]}
            for row in rows
            if len(row) >= 2 and row[0]
        ]
        if not columns:
            return {"availability": "missing", "reason_code": "gdesc_empty"}
        return {"availability": "observed", "columns": columns}


def normalize_result_semantics(value: Any) -> str | None:
    if value is None:
        return None
    semantics = str(value).strip().lower()
    if semantics not in RESULT_SEMANTICS:
        raise ValueError(
            "result_semantics must be ordered, unordered_multiset, scalar, or row_count_only"
        )
    return semantics


def result_semantics_for_shape(
    sql: str, declared_semantics: str | None, row_count: int, column_count: int
) -> tuple[str, str]:
    semantics = normalize_result_semantics(declared_semantics)
    if semantics is not None:
        return semantics, "declared"
    if row_count == 1 and column_count == 1:
        return "scalar", "inferred_single_cell"
    if has_top_level_order_by(sql):
        return "ordered", "inferred_top_level_order_by"
    return "unordered_multiset", "relational_default"


def result_type_evidence(
    column_count: int, result_description: dict[str, Any]
) -> dict[str, Any]:
    description_columns = result_description.get("columns", [])
    observed_types = (
        isinstance(description_columns, list)
        and len(description_columns) == column_count
        and result_description.get("availability") == "observed"
    )
    column_types = description_columns if observed_types else []
    return {
        "column_type_signature": (
            hashlib.sha256(
                json.dumps(
                    [column.get("type") for column in column_types],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if observed_types
            else None
        ),
        "column_type_signature_status": "observed" if observed_types else "missing",
        "column_types": column_types,
    }


class _ResultStreamError(ValueError):
    """A fixed reason code, never result content."""


class _ResultPipe(io.RawIOBase):
    """Deadline-aware, counted reads, including when a child holds stdout open."""

    def __init__(self, process: subprocess.Popen[bytes], deadline: float) -> None:
        super().__init__()
        assert process.stdout is not None
        self.fd = process.stdout.fileno()
        self.deadline = deadline
        self.size_bytes = 0
        self.line_count = 0
        self.eof = False
        self.last_byte = b""
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.fd, selectors.EVENT_READ)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or not self.selector.select(remaining):
            raise TimeoutError("result stream deadline")
        data = os.read(self.fd, len(buffer))
        self.size_bytes += len(data)
        self.line_count += data.count(b"\n")
        if data:
            self.last_byte = data[-1:]
        else:
            self.eof = True
        buffer[: len(data)] = data
        return len(data)

    def close(self) -> None:
        self.selector.close()
        super().close()


class _StreamingResult:
    def __init__(self) -> None:
        self.column_count = 0
        self.row_count = 0
        self.ordered = hashlib.sha256()
        self.row_hash_xor = 0
        self.row_hash_sum = 0

    def consume(self, pipe: _ResultPipe, null_marker: str) -> None:
        # Keep csv's existing field limit; changing it would also affect legacy
        # executions in this process. Bound whole records independently below.
        record_chars = 0
        with io.TextIOWrapper(io.BufferedReader(pipe), encoding="utf-8", newline="") as text:
            def lines():
                nonlocal record_chars
                while True:
                    line = text.readline(STREAM_MAX_RECORD_CHARS - record_chars + 1)
                    if not line:
                        return
                    record_chars += len(line)
                    if record_chars > STREAM_MAX_RECORD_CHARS:
                        raise _ResultStreamError("record_limit_exceeded")
                    yield line

            reader = csv.reader(lines(), strict=True)
            header = next(reader, None)
            if not header:
                raise _ResultStreamError("missing_csv_header")
            self.column_count = len(header)
            while True:
                if time.monotonic() >= pipe.deadline:
                    raise TimeoutError("result stream deadline")
                record_chars = 0
                row = next(reader, None)
                if row is None:
                    break
                if len(row) != self.column_count:
                    raise _ResultStreamError("csv_column_count_mismatch")
                encoded = json.dumps(
                    [None if value == null_marker else value for value in row],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.ordered.update(encoded)
                self.ordered.update(b"\n")
                row_hash = int.from_bytes(hashlib.sha256(encoded).digest(), "big")
                self.row_hash_xor ^= row_hash
                self.row_hash_sum = (self.row_hash_sum + row_hash) % (1 << 256)
                self.row_count += 1
        if pipe.last_byte != b"\n":
            raise _ResultStreamError("incomplete_csv_record")

    def digest(self, semantics: str) -> str:
        if semantics in {"ordered", "scalar"}:
            return self.ordered.hexdigest()
        if semantics == "row_count_only":
            payload = {"row_count": self.row_count}
        else:
            # Same accumulator and envelope as psql-benchmarks/psql.py. Hash
            # logical, NULL-normalized CSV rows, not physical output lines.
            payload = {
                "algorithm": "sha256-row-multiset-v1",
                "row_count": self.row_count,
                "row_hash_xor": f"{self.row_hash_xor:064x}",
                "row_hash_sum_mod_2_256": f"{self.row_hash_sum:064x}",
            }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()


def stream_query_result(
    command: list[str],
    *,
    stderr_path: Path,
    started_at: float,
    timeout_seconds: float,
    trace_id: str,
    sql: str,
    declared_semantics: str | None,
    null_marker: str,
    result_description: dict[str, Any],
) -> dict[str, Any]:
    declared_semantics = normalize_result_semantics(declared_semantics)
    deadline = time.monotonic() + timeout_seconds
    accumulator = _StreamingResult()
    process = None
    pipe = None
    exit_code = None
    timed_out = False
    error = None
    try:
        with stderr_path.open("wb") as stderr:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=stderr,
                bufsize=0,
                env={**os.environ, "PGAPPNAME": trace_id, "PGCLIENTENCODING": "UTF8"},
                start_new_session=True,
            )
            pipe = _ResultPipe(process, deadline)
            accumulator.consume(pipe, null_marker)
            exit_code = process.wait(timeout=max(0.0, deadline - time.monotonic()))
            if exit_code != 0:
                error = "psql_failed"
            elif declared_semantics == "scalar" and (
                accumulator.row_count != 1 or accumulator.column_count != 1
            ):
                error = "invalid_scalar_shape"
    except (TimeoutError, subprocess.TimeoutExpired):
        timed_out = True
        error = "timeout"
    except _ResultStreamError as exc:
        error = str(exc)
    except csv.Error:
        error = "csv_parse_failed"
    except (OSError, UnicodeError) as exc:
        # Do not copy exception messages: decoding/parsing errors can contain rows.
        error = type(exc).__name__
    finally:
        if pipe is not None:
            pipe.close()
        if process is not None:
            if error is not None or exit_code is None:
                terminate_process_group(process)
                try:
                    process.wait(timeout=STREAM_TERMINATE_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
                finally:
                    # Kill descendants too, even if the group leader already exited.
                    kill_process_group(process)
            exit_code = process.wait(timeout=5.0)
            if process.stdout is not None:
                process.stdout.close()
    finished_at = time.time()
    complete = error is None and pipe is not None and pipe.eof and exit_code == 0
    semantics, semantics_source = result_semantics_for_shape(
        sql, declared_semantics, accumulator.row_count, accumulator.column_count
    )
    types = result_type_evidence(accumulator.column_count, result_description)
    result = QueryExecutionResult(
        status="complete" if complete else "timed_out" if timed_out else "failed",
        exit_code=exit_code,
        started_at_unix=started_at,
        finished_at_unix=finished_at,
        duration_ms=(finished_at - started_at) * 1000.0,
        timed_out=timed_out,
        result_limit_exceeded=False,
        result_path=None,
        stderr_path="execution/stderr.log",
        result_size_bytes=pipe.size_bytes if pipe is not None else 0,
        result_line_count=pipe.line_count if pipe is not None else 0,
        result_row_count=accumulator.row_count,
        result_sha256=accumulator.digest(semantics) if complete else None,
        result_semantics=semantics,
        result_semantics_source=semantics_source,
        canonicalization_version=STREAM_CANONICALIZATION_VERSION,
        **types,
        null_encoding="psql_null_marker_v1",
        hash_algorithm="sha256",
        verification_strength=(
            "unavailable" if not complete else "weak" if semantics == "row_count_only"
            else "strong" if types["column_type_signature"] is not None else "bounded"
        ),
    )
    return {
        **asdict(result),
        "result_storage": "stream_only",
        "result_complete": complete,
        "result_error": error,
        "result_record_limit_chars": STREAM_MAX_RECORD_CHARS,
        "result_field_limit_chars": csv.field_size_limit(),
    }


def canonical_result_evidence(
    payload: bytes,
    *,
    sql: str,
    declared_semantics: str | None,
    null_marker: str,
    result_description: dict[str, Any],
) -> dict[str, Any]:
    semantics = normalize_result_semantics(declared_semantics)
    try:
        parsed = list(csv.reader(io.StringIO(payload.decode("utf-8"))))
    except (UnicodeDecodeError, csv.Error):
        return {
            "result_sha256": hashlib.sha256(payload).hexdigest(),
            "result_row_count": 0,
            "result_semantics": semantics or "ordered",
            "result_semantics_source": "declared" if semantics else "fallback",
            "canonicalization_version": "raw-psql-csv-v1",
            "column_type_signature": None,
            "column_type_signature_status": "missing",
            "column_types": [],
            "null_encoding": "psql_null_marker_v1",
            "hash_algorithm": "sha256",
            "verification_strength": "weak",
        }
    header = parsed[0] if parsed else []
    rows = [
        [None if value == null_marker else value for value in row]
        for row in parsed[1:]
    ]
    semantics, semantics_source = result_semantics_for_shape(
        sql, semantics, len(rows), len(header)
    )
    if semantics == "scalar" and not (len(rows) == 1 and len(header) == 1):
        raise ValueError("scalar result semantics requires exactly one row and one column")
    if semantics == "row_count_only":
        canonical_value: Any = {"row_count": len(rows)}
    elif semantics == "scalar":
        canonical_value = rows[0][0]
    else:
        encoded_rows = [
            json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows
        ]
        if semantics == "unordered_multiset":
            encoded_rows.sort()
        canonical_value = encoded_rows
    canonical = json.dumps(
        {
            "semantics": semantics,
            "columns": len(header),
            "value": canonical_value,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    types = result_type_evidence(len(header), result_description)
    return {
        "result_sha256": hashlib.sha256(canonical).hexdigest(),
        "result_row_count": len(rows),
        "result_semantics": semantics,
        "result_semantics_source": semantics_source,
        "canonicalization_version": RESULT_CANONICALIZATION_VERSION,
        **types,
        "null_encoding": "psql_null_marker_v1",
        "hash_algorithm": "sha256",
        "verification_strength": (
            "weak"
            if semantics == "row_count_only"
            else "strong"
            if types["column_type_signature"] is not None
            else "bounded"
        ),
    }


def result_description_sql(
    sql: str,
    *,
    timeout_seconds: float,
    read_only: bool,
    session_settings: dict[str, str] | None,
) -> str:
    timeout_ms = max(1, int(timeout_seconds * 1000.0))
    statements = [f"SET statement_timeout = '{timeout_ms}ms';"]
    if read_only:
        statements.append("BEGIN READ ONLY;")
    for name, value in normalize_session_settings(session_settings).items():
        escaped_value = value.replace("'", "''")
        statements.append(f"SET LOCAL {name} = '{escaped_value}';")
    statements.append(sql.strip().rstrip(";") + "\n\\gdesc")
    if read_only:
        statements.append("ROLLBACK;")
    return "\n".join(statements) + "\n"


def terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def wait_for_query_process(
    process: subprocess.Popen[bytes],
    *,
    result_path: Path,
    timeout_seconds: float,
    max_result_bytes: int,
) -> tuple[int, bool, bool]:
    """Wait without quantizing successful query completion to a polling interval."""
    stopped = threading.Event()
    timed_out = threading.Event()
    result_limit_exceeded = threading.Event()
    deadline = time.monotonic() + timeout_seconds

    def watchdog() -> None:
        while not stopped.wait(0.01):
            if result_path.stat().st_size > max_result_bytes:
                result_limit_exceeded.set()
                terminate_process_group(process)
                return
            if time.monotonic() >= deadline:
                timed_out.set()
                terminate_process_group(process)
                return

    monitor = threading.Thread(
        target=watchdog,
        name="citracer-query-watchdog",
        daemon=True,
    )
    monitor.start()
    try:
        exit_code = process.wait()
    finally:
        stopped.set()
        monitor.join(timeout=1.0)
    if timed_out.is_set() or result_limit_exceeded.is_set():
        try:
            exit_code = process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            kill_process_group(process)
            exit_code = process.wait(timeout=5.0)
    return exit_code, timed_out.is_set(), result_limit_exceeded.is_set()


def kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def normalize_session_settings(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("session_settings must be an object")
    if len(value) > 32:
        raise ValueError("session_settings may contain at most 32 settings")
    result: dict[str, str] = {}
    for raw_name, raw_value in value.items():
        name = str(raw_name).strip().lower()
        if name not in SESSION_SETTING_NAMES and not name.startswith("citus."):
            raise ValueError(f"session setting is not allowlisted: {name}")
        setting = str(raw_value).strip()
        if not setting or len(setting) > 128 or "\x00" in setting:
            raise ValueError(f"invalid value for session setting: {name}")
        result[name] = setting
    return dict(sorted(result.items()))


def session_sql(
    sql: str,
    *,
    trace_id: str,
    timeout_seconds: float,
    read_only: bool,
    session_settings: dict[str, str] | None = None,
) -> str:
    escaped_trace = trace_id.replace("'", "''")
    escaped_application = trace_application_name(trace_id).replace("'", "''")
    timeout_ms = max(1, int(timeout_seconds * 1000.0))
    statements = [
        f"SET application_name = '{escaped_application}';",
        "SET postgres_fdw.application_name = '%a';",
        f"SET citracer.trace_id = '{escaped_trace}';",
        f"SET statement_timeout = '{timeout_ms}ms';",
    ]
    if read_only:
        statements.extend(
            [
                "SET default_transaction_read_only = on;",
                "BEGIN READ ONLY;",
            ]
        )
    for name, value in normalize_session_settings(session_settings).items():
        escaped_value = value.replace("'", "''")
        statements.append(f"SET LOCAL {name} = '{escaped_value}';")
    statements.append(sql.rstrip() + ("" if sql.rstrip().endswith(";") else ";"))
    if read_only:
        statements.append("COMMIT;")
    return "\n".join(statements) + "\n"
