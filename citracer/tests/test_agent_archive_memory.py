import io
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from citracer.agent.config import NodeAgentConfig
from citracer.agent.http import AgentRequestHandler
from citracer.agent.protocol import parse_capture_request
from citracer.agent.runtime import CaptureRuntime


class AgentArchiveMemoryTest(unittest.TestCase):
    def runtime(self, root):
        runtime = CaptureRuntime(
            NodeAgentConfig(
                node_id="node-a",
                logical_region="eu",
                node_role="worker",
                spool_dir=root,
                auth_required=False,
                enabled_collectors=frozenset({"clock"}),
            )
        )
        self.addCleanup(runtime.close)
        runtime.start(
            parse_capture_request(
                {
                    "capture_id": "test-archive",
                    "trace_tokens": [],
                    "collectors": [{"name": "clock"}],
                    "ttl_seconds": 30,
                },
                max_ttl_seconds=60,
            )
        )
        runtime.stop("test-archive")
        return runtime

    def test_terminal_archive_is_reused_without_rewriting_open_inode(self):
        with TemporaryDirectory() as directory:
            runtime = self.runtime(Path(directory))
            path = runtime.archive("test-archive")
            before = path.stat()
            with path.open("rb") as reader:
                expected = reader.read()
                with patch(
                    "citracer.agent.runtime.tarfile.open", side_effect=AssertionError("rewritten")
                ):
                    self.assertEqual(runtime.archive("test-archive"), path)
                reader.seek(0)
                self.assertEqual(reader.read(), expected)
            self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(path.stat().st_ino, before.st_ino)

    def test_failed_archive_is_never_published_and_can_be_retried(self):
        with TemporaryDirectory() as directory:
            runtime = self.runtime(Path(directory))
            with patch(
                "citracer.agent.runtime.tarfile.TarFile.add",
                side_effect=OSError("disk write failed"),
            ):
                with self.assertRaises(OSError):
                    runtime.archive("test-archive")
            self.assertFalse(list(Path(directory).glob("*.gz*")))
            self.assertTrue(runtime.archive("test-archive").exists())

    def test_cached_archive_still_obeys_current_size_limit(self):
        with TemporaryDirectory() as directory:
            runtime = self.runtime(Path(directory))
            path = runtime.archive("test-archive")
            runtime.config = replace(runtime.config, max_archive_bytes=1)
            with self.assertRaisesRegex(ValueError, "size limit"):
                runtime.archive("test-archive")
            self.assertTrue(path.exists())

    def test_http_streams_archive_without_whole_file_read(self):
        with TemporaryDirectory() as directory:
            runtime = self.runtime(Path(directory))
            path = runtime.archive("test-archive")
            expected = path.read_bytes()
            sink = io.BytesIO()
            handler = SimpleNamespace(
                server=SimpleNamespace(runtime=runtime),
                wfile=sink,
                send_response=Mock(),
                send_header=Mock(),
                end_headers=Mock(),
                send_json=Mock(),
            )
            import shutil

            original = shutil.copyfileobj

            def bounded_copy(source, target, length):
                self.assertEqual(length, 1024 * 1024)
                original(source, target, length)

            with (
                patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")),
                patch("citracer.agent.http.shutil.copyfileobj", side_effect=bounded_copy),
            ):
                AgentRequestHandler.handle_archive(handler, "test-archive")
            self.assertEqual(sink.getvalue(), expected)
            handler.send_header.assert_any_call("Content-Length", str(len(expected)))
            handler.send_json.assert_not_called()
