from __future__ import annotations

import hmac
import json
import math
import os
import re
import shutil
import time
from pathlib import Path
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from citracer.agent.protocol import parse_capture_request, validate_identifier
from citracer.agent.runtime import CaptureRuntime

CAPTURE_PATH_RE = re.compile(r"^/v1/captures/([^/]+)(?:/(stop|archive))?$")


def _static_clock_identity() -> tuple[str | None, str | None, int]:
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if not re.fullmatch(r"[0-9a-f-]{36}", boot_id):
            boot_id = None
    except OSError:
        boot_id = None
    try:
        namespace = os.readlink("/proc/self/ns/time")
    except OSError:
        namespace = None
    resolution_ns = max(1, math.ceil(time.get_clock_info("monotonic").resolution * 1e9))
    return boot_id, namespace, resolution_ns


_CLOCK_BOOT_ID, _CLOCK_NAMESPACE, _CLOCK_RESOLUTION_NS = _static_clock_identity()


def monotonic_clock_sample() -> dict[str, Any]:
    """Additional raw probe evidence; does not certify clock alignment."""
    return {
        "clock_boot_id": _CLOCK_BOOT_ID,
        "clock_namespace": _CLOCK_NAMESPACE,
        "monotonic_ns": time.monotonic_ns(),
        "clock_resolution_ns": _CLOCK_RESOLUTION_NS,
    }


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, runtime: CaptureRuntime, token: str | None) -> None:
        self.runtime = runtime
        self.token = token
        super().__init__((runtime.config.bind_host, runtime.config.port), AgentRequestHandler)


class AgentRequestHandler(BaseHTTPRequestHandler):
    server: AgentHTTPServer
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def do_GET(self) -> None:
        request_received_at_unix = time.time()
        if not self.authorized():
            return
        if self.path == "/v1/clock":
            self.send_json(
                HTTPStatus.OK,
                {
                    "schema_version": "citracer-clock-probe-v1",
                    **monotonic_clock_sample(),
                    "request_received_at_unix": request_received_at_unix,
                    "response_generated_at_unix": time.time(),
                    "node_id": self.server.runtime.config.node_id,
                },
            )
            return
        if self.path == "/v1/health":
            self.send_json(HTTPStatus.OK, self.server.runtime.health())
            return
        if self.path == "/v1/hardware":
            self.send_json(HTTPStatus.OK, self.server.runtime.hardware_inventory())
            return
        match = CAPTURE_PATH_RE.fullmatch(self.path)
        if match and match.group(2) is None:
            self.handle_status(match.group(1))
            return
        if match and match.group(2) == "archive":
            self.handle_archive(match.group(1))
            return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self.authorized():
            return
        if self.path == "/v1/captures":
            self.handle_start()
            return
        match = CAPTURE_PATH_RE.fullmatch(self.path)
        if match and match.group(2) == "stop":
            self.handle_stop(match.group(1))
            return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_DELETE(self) -> None:
        if not self.authorized():
            return
        match = CAPTURE_PATH_RE.fullmatch(self.path)
        if match and match.group(2) is None:
            self.handle_delete(match.group(1))
            return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def authorized(self) -> bool:
        expected = self.server.token
        if not self.server.runtime.config.auth_required:
            return True
        supplied = self.headers.get("Authorization", "")
        valid = (
            bool(expected)
            and supplied.startswith("Bearer ")
            and hmac.compare_digest(supplied[7:], expected)
        )
        if not valid:
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return valid

    def handle_start(self) -> None:
        try:
            request = parse_capture_request(
                self.read_json(),
                max_ttl_seconds=self.server.runtime.config.max_capture_seconds,
            )
            self.send_json(HTTPStatus.CREATED, self.server.runtime.start(request))
        except (ValueError, RuntimeError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def handle_status(self, capture_id: str) -> None:
        try:
            validate_identifier(capture_id, "capture_id")
            self.send_json(HTTPStatus.OK, self.server.runtime.status(capture_id))
        except (KeyError, ValueError) as exc:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def handle_stop(self, capture_id: str) -> None:
        try:
            validate_identifier(capture_id, "capture_id")
            self.read_json(allow_empty=True)
            self.send_json(HTTPStatus.OK, self.server.runtime.stop(capture_id))
        except (KeyError, ValueError) as exc:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def handle_archive(self, capture_id: str) -> None:
        try:
            validate_identifier(capture_id, "capture_id")
            path = self.server.runtime.archive(capture_id)
            with path.open("rb") as body:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Length", str(os.fstat(body.fileno()).st_size))
                self.end_headers()
                shutil.copyfileobj(body, self.wfile, length=1024 * 1024)
        except (KeyError, ValueError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def handle_delete(self, capture_id: str) -> None:
        try:
            validate_identifier(capture_id, "capture_id")
            self.send_json(HTTPStatus.OK, self.server.runtime.delete(capture_id))
        except (KeyError, ValueError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def read_json(self, *, allow_empty: bool = False) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0 and allow_empty:
            return {}
        if length <= 0 or length > self.server.runtime.config.max_request_bytes:
            raise ValueError("invalid request body size")
        return json.loads(self.rfile.read(length))

    def send_json(self, status: HTTPStatus, value: Any) -> None:
        body = (json.dumps(value, separators=(",", ":")) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return
