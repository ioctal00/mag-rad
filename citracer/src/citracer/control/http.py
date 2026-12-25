from __future__ import annotations

import gzip
import hmac
import json
import re
import shutil
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from citracer.control.runtime import ControllerRuntime
from citracer.control.store import RUN_ID_RE, media_type

RUN_PATH_RE = re.compile(
    r"^/v1/runs/([^/]+)(?:/(wait|artifacts|views)(?:/(.*))?)?$"
)
EXAMPLE_PATH_RE = re.compile(r"^/v1/examples/([^/]+)$")
TARGET_SCHEMA_PATH_RE = re.compile(r"^/v1/targets/([^/]+)/schema$")


class ControllerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, runtime: ControllerRuntime, token: str | None) -> None:
        self.runtime = runtime
        self.token = token
        super().__init__(
            (runtime.config.bind_host, runtime.config.port),
            ControllerRequestHandler,
        )


class ControllerRequestHandler(BaseHTTPRequestHandler):
    server: ControllerHTTPServer
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.add_cors_headers()
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/v1/health":
            self.send_json(HTTPStatus.OK, self.server.runtime.health())
            return
        if not self.authorized():
            return
        try:
            if parsed.path == "/v1/system":
                query = parse_qs(parsed.query)
                self.send_json(
                    HTTPStatus.OK,
                    self.server.runtime.system(
                        include_node_health=query.get("nodes") == ["true"],
                        refresh_targets=query.get("targets") == ["true"],
                    ),
                )
                return
            if parsed.path == "/v1/hardware":
                self.send_json(
                    HTTPStatus.OK,
                    self.server.runtime.hardware_inventory(),
                )
                return
            if parsed.path == "/v1/examples":
                self.send_json(
                    HTTPStatus.OK,
                    {"examples": self.server.runtime.list_examples()},
                )
                return
            if parsed.path == "/v1/query-templates":
                self.send_json(
                    HTTPStatus.OK,
                    {"templates": self.server.runtime.list_query_templates()},
                )
                return
            target_schema_match = TARGET_SCHEMA_PATH_RE.fullmatch(parsed.path)
            if target_schema_match:
                self.send_json(
                    HTTPStatus.OK,
                    self.server.runtime.database_schema(
                        unquote(target_schema_match.group(1))
                    ),
                )
                return
            example_match = EXAMPLE_PATH_RE.fullmatch(parsed.path)
            if example_match:
                self.send_json(
                    HTTPStatus.OK,
                    self.server.runtime.example_trace(unquote(example_match.group(1))),
                )
                return
            if parsed.path == "/v1/runs":
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", ["100"])[0])
                self.send_json(
                    HTTPStatus.OK,
                    {"runs": self.server.runtime.list_runs(limit=limit)},
                )
                return
            match = RUN_PATH_RE.fullmatch(parsed.path)
            if not match:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            run_id, resource, remainder = match.groups()
            if not RUN_ID_RE.fullmatch(run_id):
                raise ValueError("invalid run ID")
            if resource is None:
                self.send_json(HTTPStatus.OK, self.server.runtime.status(run_id))
                return
            if resource == "wait":
                query = parse_qs(parsed.query)
                state = self.server.runtime.wait(
                    run_id,
                    after_revision=int(query.get("after_revision", ["0"])[0]),
                    timeout_seconds=float(query.get("timeout_seconds", ["20"])[0]),
                )
                self.send_json(HTTPStatus.OK, state)
                return
            if resource == "views" and remainder:
                self.send_json(
                    HTTPStatus.OK,
                    self.server.runtime.view(run_id, unquote(remainder)),
                )
                return
            if resource == "artifacts" and not remainder:
                self.send_json(
                    HTTPStatus.OK,
                    {"run_id": run_id, "artifacts": self.server.runtime.artifact_index(run_id)},
                )
                return
            if resource == "artifacts" and remainder:
                requested = unquote(remainder)
                self.send_file(
                    self.server.runtime.artifact(run_id, requested),
                    requested_path=requested,
                )
                return
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
        except (KeyError, ValueError, OSError, EOFError, json.JSONDecodeError) as exc:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def do_POST(self) -> None:
        if not self.authorized():
            return
        path = urlsplit(self.path).path
        resume = re.fullmatch(r"/v1/runs/([^/]+)/resume-collection", path)
        if not resume and path not in {"/v1/runs", "/v1/comparisons", "/v1/hardware/refresh"}:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            if resume:
                self.read_json(allow_empty=True)
                state = self.server.runtime.resume_collection(unquote(resume.group(1)))
                self.send_json(HTTPStatus.ACCEPTED, state)
            elif path == "/v1/runs":
                state = self.server.runtime.submit(self.read_json())
                self.send_json(HTTPStatus.ACCEPTED, state)
            elif path == "/v1/hardware/refresh":
                self.read_json(allow_empty=True)
                record = self.server.runtime.refresh_hardware_inventory()
                self.send_json(HTTPStatus.OK, record)
            else:
                record = self.server.runtime.compare_runs(self.read_json())
                self.send_json(HTTPStatus.CREATED, record)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except KeyError as exc:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def do_DELETE(self) -> None:
        if not self.authorized():
            return
        path = urlsplit(self.path).path
        match = RUN_PATH_RE.fullmatch(path)
        if not match or match.group(2) is not None:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        run_id = unquote(match.group(1))
        try:
            if not RUN_ID_RE.fullmatch(run_id):
                raise ValueError("invalid run ID")
            self.send_json(HTTPStatus.OK, self.server.runtime.delete_run(run_id))
        except ValueError as exc:
            self.send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except (KeyError, OSError) as exc:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def authorized(self) -> bool:
        if not self.server.runtime.config.auth_required:
            return True
        supplied = self.headers.get("Authorization", "")
        valid = (
            bool(self.server.token)
            and supplied.startswith("Bearer ")
            and hmac.compare_digest(supplied[7:], self.server.token)
        )
        if not valid:
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return valid

    def read_json(self, *, allow_empty: bool = False) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        maximum = self.server.runtime.config.max_request_bytes
        if length == 0 and allow_empty:
            return {}
        if length <= 0 or length > maximum:
            raise ValueError("invalid request body size")
        return json.loads(self.rfile.read(length))

    def send_json(self, status: HTTPStatus, value: Any) -> None:
        body = (json.dumps(value, sort_keys=True) + "\n").encode()
        self.send_response(status)
        self.add_cors_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, *, requested_path: str | None = None) -> None:
        if (
            requested_path is not None
            and not requested_path.lower().endswith(".gz")
            and path.suffix.lower() == ".gz"
        ):
            requested_file = Path(requested_path)
            with path.open("rb") as raw_handle:
                uncompressed_size = 0
                with gzip.GzipFile(fileobj=raw_handle, mode="rb") as gz_handle:
                    while chunk := gz_handle.read(1024 * 1024):
                        uncompressed_size += len(chunk)
                raw_handle.seek(0)
                self.send_response(HTTPStatus.OK)
                self.add_cors_headers()
                self.send_header("Content-Type", media_type(requested_file))
                self.send_header("Content-Length", str(uncompressed_size))
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{requested_file.name}"',
                )
                self.end_headers()
                with gzip.GzipFile(fileobj=raw_handle, mode="rb") as gz_handle:
                    shutil.copyfileobj(gz_handle, self.wfile, length=1024 * 1024)
            return
        self.send_response(HTTPStatus.OK)
        self.add_cors_headers()
        self.send_header("Content-Type", media_type(path))
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with path.open("rb") as handle:
            shutil.copyfileobj(handle, self.wfile, length=1024 * 1024)

    def add_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        allowed = self.server.runtime.config.cors_allowed_origins
        if origin and ("*" in allowed or origin in allowed):
            self.send_header("Access-Control-Allow-Origin", "*" if "*" in allowed else origin)
            self.send_header("Vary", "Origin")

    def log_message(self, format: str, *args: Any) -> None:
        return
