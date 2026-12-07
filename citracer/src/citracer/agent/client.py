from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import shutil
import socket
import tarfile
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citracer.agent import checkpoint
from citracer.agent.protocol import validate_identifier


@dataclass(frozen=True)
class NodeEndpoint:
    node_id: str
    base_url: str
    token: str | None = None


class _NoDelayHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class _NoDelayHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class NodeAgentClient:
    def __init__(self, endpoint: NodeEndpoint, *, timeout_seconds: float = 15.0) -> None:
        self.endpoint = endpoint
        self.timeout_seconds = timeout_seconds
        parsed = urllib.parse.urlsplit(endpoint.base_url.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"unsupported node agent URL: {endpoint.base_url!r}")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._conn_lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None

    def close(self) -> None:
        with self._conn_lock:
            self._reset_connection()

    def _reset_connection(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _new_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return _NoDelayHTTPSConnection(
                self._host, self._port, timeout=self.timeout_seconds
            )
        return _NoDelayHTTPConnection(
            self._host, self._port, timeout=self.timeout_seconds
        )

    def _send_raw(
        self, method: str, path: str, body: bytes | None = None
    ) -> bytes:
        full_path = self._base_path + path
        headers = {
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        if self.endpoint.token:
            headers["Authorization"] = f"Bearer {self.endpoint.token}"

        with self._conn_lock:
            for attempt in range(2):
                reused = self._conn is not None
                if self._conn is None:
                    self._conn = self._new_connection()
                try:
                    self._conn.request(method, full_path, body=body, headers=headers)
                    response = self._conn.getresponse()
                    data = response.read()
                    status = response.status
                    if response.will_close:
                        self._reset_connection()
                    if status >= 400:
                        detail = data.decode(errors="replace")
                        raise RuntimeError(
                            f"node agent {self.endpoint.node_id}: {detail}"
                        )
                    return data
                except (
                    http.client.HTTPException,
                    ConnectionError,
                    BrokenPipeError,
                    TimeoutError,
                    OSError,
                ):
                    self._reset_connection()
                    if reused and attempt == 0:
                        continue
                    raise
        raise RuntimeError(f"node agent {self.endpoint.node_id}: request failed")

    def health(self) -> dict[str, Any]:
        return self.request_json("GET", "/v1/health")

    def clock(self) -> dict[str, Any]:
        return self.request_json("GET", "/v1/clock")

    def hardware_inventory(self) -> dict[str, Any]:
        return self.request_json("GET", "/v1/hardware")

    def start(self, request: dict[str, Any]) -> dict[str, Any]:
        return self.request_json("POST", "/v1/captures", request)

    def status(self, capture_id: str) -> dict[str, Any]:
        return self.request_json("GET", f"/v1/captures/{capture_id}")

    def stop(self, capture_id: str) -> dict[str, Any]:
        return self.request_json("POST", f"/v1/captures/{capture_id}/stop", {})

    def archive(self, capture_id: str) -> bytes:
        return self._send_raw("GET", f"/v1/captures/{capture_id}/archive")

    def delete(self, capture_id: str) -> dict[str, Any]:
        return self.request_json("DELETE", f"/v1/captures/{capture_id}")

    def request_json(
        self, method: str, path: str, value: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        body = (
            None
            if value is None
            else json.dumps(value, separators=(",", ":")).encode()
        )
        raw = self._send_raw(method, path, body)
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise RuntimeError(f"node agent {self.endpoint.node_id} returned non-object JSON")
        return payload


class DistributedCaptureCoordinator:
    def __init__(self, endpoints: list[NodeEndpoint], *, timeout_seconds: float = 15.0) -> None:
        if not endpoints:
            raise ValueError("at least one node endpoint is required")
        self.clients = {
            endpoint.node_id: NodeAgentClient(endpoint, timeout_seconds=timeout_seconds)
            for endpoint in endpoints
        }

    def health(self) -> dict[str, Any]:
        return self._fanout(lambda _node, client: client.health())

    def health_report(self) -> dict[str, Any]:
        """Return UI/discovery health without hiding healthy nodes behind one failure."""
        return self._fanout_tolerant(
            lambda _node, client: client.health(),
            failure_status="node_health_failed",
        )

    def hardware_inventory(self) -> dict[str, Any]:
        return self._fanout_tolerant(
            lambda _node, client: client.hardware_inventory(),
            failure_status="hardware_inventory_failed",
        )

    def calibrate_clocks(
        self,
        *,
        samples: int = 3,
        tolerate_failures: bool = False,
    ) -> dict[str, Any]:
        if samples < 1:
            raise ValueError("clock calibration requires at least one sample")

        def probe(_node: str, client: NodeAgentClient) -> dict[str, Any]:
            candidates: list[dict[str, float]] = []
            for _ in range(samples):
                started = time.time()
                sample = client.clock()
                finished = time.time()
                remote_received = float(sample["request_received_at_unix"])
                remote_generated = float(sample["response_generated_at_unix"])
                if remote_generated < remote_received:
                    raise ValueError("node clock probe timestamps are not ordered")
                midpoint = (started + finished) / 2.0
                remote = (remote_received + remote_generated) / 2.0
                server_processing = remote_generated - remote_received
                network_round_trip = max((finished - started) - server_processing, 0.0)
                candidates.append(
                    {
                        "controller_midpoint_unix": midpoint,
                        "remote_sampled_at_unix": remote,
                        "round_trip_ms": (finished - started) * 1000.0,
                        "server_processing_ms": server_processing * 1000.0,
                        "network_round_trip_ms": network_round_trip * 1000.0,
                        "remote_minus_controller_ms": (remote - midpoint) * 1000.0,
                        "uncertainty_ms": network_round_trip * 500.0,
                    }
                )
            best = min(candidates, key=lambda item: item["network_round_trip_ms"])
            return {"status": "available", **best, "sample_count": samples}

        if tolerate_failures:
            return self._fanout_tolerant(
                probe,
                failure_status="clock_probe_failed",
            )
        return self._fanout(probe)

    def start(self, requests: dict[str, dict[str, Any]]) -> dict[str, Any]:
        if set(requests) != set(self.clients):
            raise ValueError("capture requests must cover exactly the configured nodes")
        started: dict[str, dict[str, Any]] = {}
        failure: Exception | None = None
        with ThreadPoolExecutor(max_workers=len(self.clients)) as executor:
            futures = {
                executor.submit(client.start, requests[node]): node
                for node, client in self.clients.items()
            }
            for future in as_completed(futures):
                node = futures[future]
                try:
                    started[node] = future.result()
                except Exception as exc:
                    failure = failure or exc
        if failure is not None:
            for node, response in started.items():
                capture_id = str(response.get("capture_id") or "")
                if capture_id:
                    try:
                        self.clients[node].stop(capture_id)
                        self.clients[node].delete(capture_id)
                    except Exception:
                        pass
            raise failure
        return dict(sorted(started.items()))

    def stop_and_collect(
        self,
        captures: dict[str, str],
        output_dir: Path,
        *,
        delete_remote: bool = True,
        retain_archives: bool = True,
    ) -> dict[str, Any]:
        if set(captures) != set(self.clients):
            raise ValueError("capture IDs must cover exactly the configured nodes")
        output_dir.mkdir(parents=True, exist_ok=True)

        # Control and capture CLI can both resume a directory. Serialize only
        # that capture, while its node transfers continue to run concurrently.
        import fcntl

        with (output_dir / ".collection.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            request_file = output_dir / ".collection.json"
            for node, capture_id in captures.items():
                validate_identifier(node, "node ID")
                validate_identifier(capture_id, "capture ID")
            if request_file.exists():
                if json.loads(request_file.read_bytes()) != captures:
                    raise ValueError("capture IDs differ from the checkpoint")
                # A killed download can leave staging files. No uncommitted node
                # is deleted remotely, and a published node lives outside staging.
                for stale in output_dir.glob(".collect-*"):
                    if stale.is_dir() and not stale.is_symlink():
                        shutil.rmtree(stale)
            else:
                # Old outputs have no collection request file. A mistyped
                # --state must not bind their existing data to different IDs.
                legacy = output_dir / "distributed-capture.json"
                if legacy.is_file():
                    recorded = json.loads(legacy.read_bytes())
                    known = {
                        node: entry["capture"].get("capture_id")
                        for node, entry in recorded.get("nodes", {}).items()
                    }
                    known.update({
                        node: entry.get("stop", {}).get("capture_id")
                        for node, entry in recorded.get("failures", {}).items()
                    })
                    if any(node not in captures or (cid and captures[node] != cid)
                           for node, cid in known.items()):
                        raise ValueError("capture IDs differ from the distributed manifest")
                checkpoint.save_record(request_file, captures)
            return self._collect_nodes(captures, output_dir, delete_remote, retain_archives)

    def _collect_nodes(
        self, captures: dict[str, str], output_dir: Path,
        delete_remote: bool, retain_archives: bool,
    ) -> dict[str, Any]:
        manifest_file = output_dir / "distributed-capture.json"
        previous = json.loads(manifest_file.read_bytes()) if manifest_file.exists() else {}

        def collect_one(node: str, client: NodeAgentClient) -> tuple[str, dict[str, Any]]:
            capture_id = captures[node]
            node_dir = output_dir / node
            saved = checkpoint.resume_node(
                output_dir, node, capture_id, previous.get("nodes", {}).get(node), retain_archives
            )
            if saved is not None:
                return "node", clean_remote(node, client, saved)
            try:
                stop_result: Any = client.stop(capture_id)
            except Exception as exc:
                stop_result = {"status": "stop_failed", "error": str(exc)}
            try:
                body: Any = client.archive(capture_id)
            except Exception as exc:
                body = {"status": "archive_failed", "error": str(exc)}
            if not isinstance(body, bytes):
                failure: dict[str, Any] = {
                    "stage": "archive",
                    "stop": stop_result,
                    "archive": body,
                }
                if delete_remote:
                    failure["remote_cleanup"] = {
                        "status": "retained_after_archive_failure"
                    }
                return "failure", failure
            if not isinstance(stop_result, dict) or stop_result.get("status") != "complete":
                partial_dir = output_dir / "partial" / node
                partial_dir.mkdir(parents=True, exist_ok=True)
                safe_extract_tar_gz(body, partial_dir)
                partial_archive = output_dir / "partial" / f"{node}.tar.gz"
                partial_archive.write_bytes(body)
                failure = {
                    "stage": "stop",
                    "stop": stop_result,
                    "archive_retrieved": True,
                    "partial_artifact_dir": str(partial_dir.relative_to(output_dir)),
                    "partial_archive": str(partial_archive.relative_to(output_dir)),
                    "archive_size_bytes": len(body),
                    "archive_sha256": hashlib.sha256(body).hexdigest(),
                }
                if delete_remote:
                    failure["remote_cleanup"] = {"status": "retained_after_stop_failure"}
                return "failure", failure
            with tempfile.TemporaryDirectory(dir=output_dir, prefix=f".collect-{node}-") as temporary:
                stage = Path(temporary)
                staged_node = stage / node
                staged_node.mkdir()
                try:
                    safe_extract_tar_gz(body, staged_node)
                    if (
                        stop_result.get("capture_id") != capture_id
                        or (stop_result.get("node") or {}).get("node_id") != node
                    ):
                        raise ValueError("node or capture ID differs from request")
                    files = checkpoint.file_manifest(staged_node / capture_id, sync=True)
                    checkpoint.check_artifacts(stop_result, files)
                except (ValueError, EOFError, tarfile.TarError) as exc:
                    return "failure", {
                        "stage": "verify",
                        "error": str(exc),
                        "stop": stop_result,
                        "remote_cleanup": {"status": "retained_after_archive_failure"},
                    }
                archive_name = f"{node}.tar.gz" if retain_archives else None
                if archive_name:
                    with (stage / archive_name).open("wb") as handle:
                        handle.write(body)
                        handle.flush()
                        os.fsync(handle.fileno())
                    (stage / archive_name).replace(output_dir / archive_name)
                entry = {
                    "capture": stop_result,
                    "archive": archive_name,
                    "archive_retained": retain_archives,
                    "archive_size_bytes": len(body),
                    "archive_sha256": hashlib.sha256(body).hexdigest(),
                    "remote_cleanup": {"status": "pending" if delete_remote else "retained_by_request"},
                }
                checkpoint.save_record(
                    staged_node / ".checkpoint.json", {"files": files, "entry": entry}
                )
                staged_node.rename(node_dir)
                checkpoint.sync_dir(output_dir)
            return "node", clean_remote(node, client, entry)

        def clean_remote(node: str, client: NodeAgentClient, entry: dict) -> dict:
            if delete_remote and entry.get("remote_cleanup", {}).get("status") != "deleted":
                try:
                    entry["remote_cleanup"] = client.delete(captures[node])
                except Exception as exc:
                    entry["remote_cleanup"] = {"status": "cleanup_failed", "error": str(exc)}
                path = output_dir / node / ".checkpoint.json"
                if path.is_file():
                    saved = json.loads(path.read_bytes())
                    checkpoint.save_record(path, {"files": saved["files"], "entry": entry})
            return entry

        outcomes: dict[str, tuple[str, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=len(self.clients)) as executor:
            futures = {
                executor.submit(collect_one, node, self.clients[node]): node
                for node in sorted(captures)
            }
            for future in as_completed(futures):
                node = futures[future]
                outcomes[node] = future.result()

        nodes: dict[str, Any] = {}
        failures: dict[str, Any] = {}
        for node in sorted(captures):
            kind, entry = outcomes[node]
            if kind == "node":
                nodes[node] = entry
            else:
                failures[node] = entry

        manifest = {
            "schema_version": "citracer-distributed-capture-v1",
            "nodes": nodes,
            "failures": failures,
            "complete": not failures and len(nodes) == len(captures),
            "requested_node_count": len(captures),
            "collected_node_count": len(nodes),
        }
        if "clock_alignment" in previous:
            manifest["clock_alignment"] = previous["clock_alignment"]
        checkpoint.save_record(manifest_file, manifest)
        return manifest

    def _fanout(self, operation: Any) -> dict[str, Any]:
        results: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=len(self.clients)) as executor:
            futures = {
                executor.submit(operation, node, client): node
                for node, client in self.clients.items()
            }
            for future in as_completed(futures):
                node = futures[future]
                results[node] = future.result()
        return dict(sorted(results.items()))

    def _fanout_tolerant(
        self,
        operation: Any,
        *,
        failure_status: str = "operation_failed",
        nodes: set[str] | None = None,
    ) -> dict[str, Any]:
        results: dict[str, Any] = {}
        selected = sorted(nodes if nodes is not None else self.clients)
        if not selected:
            return results
        with ThreadPoolExecutor(max_workers=len(selected)) as executor:
            futures = {
                executor.submit(operation, node, self.clients[node]): node
                for node in selected
            }
            for future in as_completed(futures):
                node = futures[future]
                try:
                    results[node] = future.result()
                except Exception as exc:
                    results[node] = {"status": failure_status, "error": str(exc)}
        return dict(sorted(results.items()))


def load_endpoints(path: Path) -> list[NodeEndpoint]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), list):
        raise ValueError("coordinator config must contain a nodes list")
    endpoints: list[NodeEndpoint] = []
    for item in raw["nodes"]:
        if not isinstance(item, dict):
            raise ValueError("each coordinator node must be an object")
        token_env = str(item.get("token_env") or "")
        token = os.environ.get(token_env) if token_env else None
        if token_env and token is None:
            raise ValueError(f"required token environment variable is unset: {token_env}")
        endpoints.append(
            NodeEndpoint(
                node_id=str(item["node_id"]),
                base_url=str(item["base_url"]),
                token=token,
            )
        )
    if len({item.node_id for item in endpoints}) != len(endpoints):
        raise ValueError("coordinator config contains duplicate node IDs")
    return endpoints


def safe_extract_tar_gz(body: bytes, output_dir: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
        root = output_dir.resolve()
        for member in archive.getmembers():
            target = (output_dir / member.name).resolve()
            if root != target and root not in target.parents:
                raise ValueError(f"unsafe archive path: {member.name}")
            if member.issym() or member.islnk():
                raise ValueError(f"links are not allowed in capture archives: {member.name}")
        archive.extractall(output_dir, filter="data")
