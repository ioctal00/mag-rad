from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import tracemalloc
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from citracer.analysis.diff_evaluation import compare_results
from citracer.control.config import QueryTarget
from citracer.control.execution import (
    STREAM_CANONICALIZATION_VERSION,
    PsqlQueryExecutor,
    canonical_result_evidence,
    stream_query_result,
)
from citracer.control.http import ControllerHTTPServer
from citracer.control.runtime import compatible_result_signatures
from citracer.control.store import RunStore


class StreamingExecutionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run_number = 0
        self.description = {
            "availability": "observed",
            "columns": [{"name": "value", "type": "text"}],
        }
        self.processes: list[subprocess.Popen] = []
        self.addCleanup(self.clean_processes)

    def clean_processes(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)

    def execute(
        self,
        payload: bytes = b"value\n1\n2\n",
        *,
        program: str | None = None,
        semantics: str | None = None,
        sql: str = "SELECT value FROM example",
        timeout: float = 3.0,
        cap: int = 64 * 1024 * 1024,
        stream: str | None = "1",
        trace_id: str = "stream-test",
    ) -> dict:
        self.run_number += 1
        run_dir = self.root / str(self.run_number)
        (run_dir / "execution").mkdir(parents=True)
        self.last_run = run_dir
        target = QueryTarget(
            target_id="fake",
            node_id="fake",
            database="fake",
            postgres_command=(
                sys.executable,
                "-c",
                program or f"import sys; sys.stdout.buffer.write({payload!r})",
            ),
        )
        real_popen = subprocess.Popen

        def spawn(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            self.processes.append(process)
            return process

        with (
            patch.dict(os.environ),
            patch.object(PsqlQueryExecutor, "describe_result", return_value=self.description),
            patch("citracer.control.execution.subprocess.Popen", side_effect=spawn),
        ):
            if stream is None:
                os.environ.pop("CITRACER_STREAM_RESULTS", None)
            else:
                os.environ["CITRACER_STREAM_RESULTS"] = stream
            result = PsqlQueryExecutor(max_result_bytes=cap).execute(
                target,
                sql,
                trace_id,
                run_dir,
                timeout_seconds=timeout,
                result_semantics=semantics,
            )
        self.assertEqual(
            json.loads((run_dir / "execution/execution.json").read_text()), result
        )
        if stream == "1":
            self.assertIsNone(result["result_path"])
            self.assertEqual(
                {path.name for path in (run_dir / "execution").iterdir()},
                {"session.sql", "stderr.log", "execution.json"},
            )
            self.assertIsNotNone(self.processes[-1].returncode)
            self.assertTrue(self.processes[-1].stdout.closed)
        return result

    def assert_incomplete(self, result: dict, status: str = "failed") -> None:
        self.assertEqual(result["status"], status)
        self.assertFalse(result["result_complete"])
        self.assertIsNone(result["result_sha256"])
        self.assertEqual(result["verification_strength"], "unavailable")
        self.assertTrue(result["result_error"])

    def test_default_and_non_opt_in_flags_preserve_legacy_artifacts_and_hash(self) -> None:
        payload = b"value\n2\n1\n"
        evidence = canonical_result_evidence(
            payload,
            sql="SELECT value FROM example",
            declared_semantics=None,
            null_marker="unused",
            result_description=self.description,
        )
        for flag in (None, "0", "true"):
            with self.subTest(flag=flag):
                result = self.execute(payload, stream=flag)
                self.assertEqual(result["status"], "complete")
                self.assertEqual(result["result_path"], "execution/result.csv")
                self.assertEqual((self.last_run / result["result_path"]).read_bytes(), payload)
                self.assertNotIn("result_storage", result)
                for key, value in evidence.items():
                    self.assertEqual(result[key], value)

    def test_default_result_cap_is_still_enforced(self) -> None:
        result = self.execute(b"value\n" + b"1\n" * 100, stream=None, cap=16)
        self.assertEqual(result["status"], "result_limit_exceeded")
        self.assertTrue(result["result_limit_exceeded"])

    def test_full_stream_above_64_mib_is_bounded_and_includes_final_row(self) -> None:
        count = 70 * 1024
        row = b"x" * 1023 + b"\n"
        program = (
            "import sys\n"
            "sys.stdout.buffer.write(b'value\\n')\n"
            "block = (b'x' * 1023 + b'\\n') * 64\n"
            f"for _ in range({count // 64}): sys.stdout.buffer.write(block)\n"
            "sys.stdout.buffer.write(b'tail\\n')\n"
        )
        tracemalloc.start()
        try:
            with patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")):
                result = self.execute(program=program, semantics="ordered", timeout=30)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        expected = hashlib.sha256()
        encoded = json.dumps([row[:-1].decode()], separators=(",", ":")).encode() + b"\n"
        for _ in range(count):
            expected.update(encoded)
        expected.update(b'["tail"]\n')
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["result_storage"], "stream_only")
        self.assertTrue(result["result_complete"])
        self.assertFalse(result["result_limit_exceeded"])
        self.assertEqual(result["result_row_count"], count + 1)
        self.assertEqual(result["result_line_count"], count + 2)
        self.assertEqual(result["result_size_bytes"], len(b"value\n") + count * len(row) + 5)
        self.assertEqual(result["result_sha256"], expected.hexdigest())
        self.assertLess(peak, 8 * 1024 * 1024)

    def test_multiset_reuses_benchmark_accumulator_and_preserves_duplicates(self) -> None:
        left = self.execute(b"value\n1\n2\n1\n")
        right = self.execute(b"value\n1\n1\n2\n")
        different = self.execute(b"value\n1\n2\n2\n")
        row_values = [int.from_bytes(hashlib.sha256(value).digest(), "big")
                      for value in (b'["1"]', b'["2"]', b'["1"]')]
        envelope = {
            "algorithm": "sha256-row-multiset-v1",
            "row_count": 3,
            "row_hash_xor": f"{row_values[0] ^ row_values[1] ^ row_values[2]:064x}",
            "row_hash_sum_mod_2_256": f"{sum(row_values) % (1 << 256):064x}",
        }
        expected = hashlib.sha256(
            json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(left["result_sha256"], expected)
        self.assertEqual(left["result_sha256"], right["result_sha256"])
        self.assertNotEqual(left["result_sha256"], different["result_sha256"])
        self.assertEqual(left["result_semantics"], "unordered_multiset")
        self.assertEqual(left["verification_strength"], "strong")
        comparison = compare_results(
            {"execution_state": {"result_evidence": left}},
            {"execution_state": {"result_evidence": right}},
        )
        self.assertEqual(comparison["summary"]["status"], "equivalent")

    def test_ordering_inference_and_explicit_override(self) -> None:
        left = self.execute(sql="SELECT value FROM example ORDER BY value")
        right = self.execute(b"value\n2\n1\n", semantics="ordered")
        unordered = self.execute(
            b"value\n2\n1\n", semantics="unordered_multiset",
            sql="SELECT value FROM example ORDER BY value",
        )
        self.assertEqual(left["result_semantics_source"], "inferred_top_level_order_by")
        self.assertNotEqual(left["result_sha256"], right["result_sha256"])
        self.assertEqual(unordered["result_sha256"], self.execute()["result_sha256"])

    def test_multiline_unicode_quoting_and_null_encoding(self) -> None:
        rows = [['comma,quote"\r\nsecond\n\u017e'], [None], [""]]

        def payload(trace_id: str, reverse: bool = False) -> bytes:
            marker = f"__CITRACER_NULL_{hashlib.sha256(trace_id.encode()).hexdigest()[:24]}__"
            output = io.StringIO(newline="")
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(["value"])
            for row in reversed(rows) if reverse else rows:
                writer.writerow([marker if value is None else value for value in row])
            return output.getvalue().encode()

        data = payload("one")
        left = self.execute(data, trace_id="one")
        right = self.execute(payload("two", reverse=True), trace_id="two")
        self.assertEqual(left["result_row_count"], 3)
        self.assertEqual(left["result_line_count"], data.count(b"\n"))
        self.assertEqual(left["result_size_bytes"], len(data))
        self.assertEqual(left["result_sha256"], right["result_sha256"])
        expected_ordered = hashlib.sha256(b"".join(
            json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
            for row in rows
        )).hexdigest()
        ordered = self.execute(data, trace_id="one", semantics="ordered")
        self.assertEqual(ordered["result_sha256"], expected_ordered)
        empty = self.execute(b'value\n""\n')
        marker = "__CITRACER_NULL_" + hashlib.sha256(b"one").hexdigest()[:24] + "__"
        null = self.execute(f"value\n{marker}\n".encode(), trace_id="one")
        self.assertNotEqual(empty["result_sha256"], null["result_sha256"])

    def test_type_evidence_version_and_missing_types(self) -> None:
        streamed = self.execute()
        legacy = self.execute(stream=None)
        self.assertEqual(streamed["column_type_signature"], legacy["column_type_signature"])
        self.assertEqual(streamed["canonicalization_version"], STREAM_CANONICALIZATION_VERSION)
        self.assertFalse(compatible_result_signatures(streamed, legacy))
        self.description["columns"][0]["type"] = "integer"
        typed = self.execute()
        self.assertFalse(compatible_result_signatures(streamed, typed))
        self.description = {"availability": "missing"}
        missing = self.execute()
        self.assertEqual(missing["verification_strength"], "bounded")
        self.assertIsNone(missing["column_type_signature"])

    def test_scalar_zero_rows_and_count_only(self) -> None:
        scalar = self.execute(b"value\n1\n")
        self.assertEqual(scalar["result_semantics"], "scalar")
        self.assertEqual(scalar["result_semantics_source"], "inferred_single_cell")
        empty = self.execute(b"value\n")
        self.assertEqual(empty["status"], "complete")
        self.assertEqual(empty["result_row_count"], 0)
        self.assert_incomplete(self.execute(semantics=" SCALAR "))
        count = self.execute(semantics="row_count_only")
        changed = self.execute(b"value\na\nb\n", semantics="row_count_only")
        self.assertEqual(count["result_sha256"], changed["result_sha256"])
        self.assertEqual(count["verification_strength"], "weak")

    def test_invalid_and_partial_csv_never_publish_a_signature(self) -> None:
        for payload in (b"", b'value\n"unterminated\n', b"value\n1", b"value\na,b\n",
                        b"value\n\xff\n", b'value\n"a"garbage\n'):
            with self.subTest(payload=payload):
                self.assert_incomplete(self.execute(payload))

    def test_process_error_after_valid_rows_and_large_stderr(self) -> None:
        result = self.execute(program=(
            "import sys\n"
            "sys.stderr.buffer.write(b'e' * 262144)\n"
            "sys.stdout.buffer.write(b'value\\n1\\n2\\n')\n"
            "sys.exit(3)\n"
        ))
        self.assert_incomplete(result)
        self.assertEqual(result["exit_code"], 3)
        self.assertEqual(result["result_row_count"], 2)
        self.assertEqual((self.last_run / "execution/stderr.log").stat().st_size, 262144)

    def test_timeout_kills_sigterm_ignoring_process_for_all_pipe_states(self) -> None:
        for body in (
            "pass",
            "os.write(1, b'value\\n1\\n\\\"partial')",
            "os.write(1, b'value\\n1\\n'); os.close(1)",
        ):
            with self.subTest(body=body):
                started = time.monotonic()
                result = self.execute(program=(
                    "import os, signal, time\n"
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                    f"{body}\n"
                    "time.sleep(60)\n"
                ), timeout=0.3)
                self.assert_incomplete(result, "timed_out")
                self.assertEqual(result["exit_code"], -signal.SIGKILL)
                self.assertLess(time.monotonic() - started, 2)

    def test_deadline_applies_to_descendant_pipe_after_parent_exit(self) -> None:
        result = self.execute(program=(
            "import os, signal, time\n"
            "if os.fork(): os._exit(0)\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "time.sleep(60)\n"
        ), timeout=0.3)
        self.assert_incomplete(result, "timed_out")
        self.assertEqual(result["exit_code"], 0)

    def test_record_guard_handles_long_and_multiline_records_without_leaking_rows(self) -> None:
        with patch("citracer.control.execution.STREAM_MAX_RECORD_CHARS", 32):
            for payload in (b"value\n" + b"sensitive" * 20 + b"\n",
                            b'value\n"' + b"secret\n" * 20 + b'"\n'):
                with self.subTest(payload=payload):
                    result = self.execute(payload)
                    self.assert_incomplete(result)
                    self.assertEqual(result["result_error"], "record_limit_exceeded")
                    self.assertNotIn("secret", json.dumps(result))

    def test_streaming_does_not_change_legacy_csv_field_limit(self) -> None:
        field_limit = csv.field_size_limit()
        self.execute()
        self.assertEqual(csv.field_size_limit(), field_limit)
        result = self.execute(program=(
            "import sys\n"
            f"sys.stdout.write('value\\n' + 'x' * {field_limit + 1} + '\\n')\n"
        ))
        self.assert_incomplete(result)
        self.assertEqual(result["result_field_limit_chars"], field_limit)
        self.assertEqual(result["result_error"], "csv_parse_failed")

    def test_artifact_api_handles_absent_csv_and_preserves_path_and_auth_checks(self) -> None:
        result = self.execute()
        store = RunStore(self.root / "store")
        state = store.create({"target_id": "fake", "sql": "SELECT 1"})
        run_id = state["run_id"]
        run_dir = store.path(run_id)
        (run_dir / "execution/execution.json").write_text(json.dumps(result))
        outside = self.root / "outside.txt"
        outside.write_text("outside-run-data")
        (run_dir / "source/outside.txt").symlink_to(outside)
        runtime = SimpleNamespace(
            config=SimpleNamespace(
                bind_host="127.0.0.1", port=0, auth_required=True, cors_allowed_origins=(),
            ),
            artifact_index=store.artifact_index,
            artifact=store.artifact_path,
        )
        server = ControllerHTTPServer(runtime, "test-token")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}/v1/runs/{run_id}/artifacts"

        def request(suffix: str = "", *, authenticated: bool = True):
            return urllib.request.urlopen(urllib.request.Request(
                base + suffix,
                headers={"Authorization": "Bearer test-token"} if authenticated else {},
            ), timeout=2)

        try:
            with request() as response:
                index = json.loads(response.read())
            paths = {artifact["path"] for artifact in index["artifacts"]}
            self.assertIn("execution/execution.json", paths)
            self.assertNotIn("execution/result.csv", paths)
            with request("/execution/execution.json") as response:
                self.assertEqual(json.loads(response.read()), result)
            for suffix in ("/execution/result.csv", "/source/outside.txt", "/%2e%2e/outside.txt"):
                with self.subTest(suffix=suffix):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        request(suffix)
                    self.assertEqual(caught.exception.code, 404)
                    self.assertNotIn(b"outside-run-data", caught.exception.read())
                    caught.exception.close()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                request("/execution/execution.json", authenticated=False)
            self.assertEqual(caught.exception.code, 401)
            caught.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_spawn_failure_is_recorded(self) -> None:
        with patch("citracer.control.execution.subprocess.Popen", side_effect=FileNotFoundError):
            # Bypass the normal fixture's process assertions for an unspawned command.
            result = stream_query_result(
                ["missing-psql"], stderr_path=self.root / "stderr.log",
                started_at=time.time(), timeout_seconds=1, trace_id="test",
                sql="SELECT 1", declared_semantics=None, null_marker="NULL",
                result_description=self.description,
            )
        self.assert_incomplete(result)
        self.assertIsNone(result["exit_code"])
        self.assertEqual(result["result_size_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
