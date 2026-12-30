from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from citracer.agent import checkpoint
from citracer.agent.assemble import assemble_trace_bundle
from citracer.agent.client import DistributedCaptureCoordinator, load_endpoints
from citracer.core.clock import build_clock_alignment
from citracer.agent.config import load_agent_config
from citracer.agent.hardware import build_hardware_context
from citracer.agent.http import AgentHTTPServer
from citracer.agent.plan_compare import compare_plan_documents
from citracer.agent.runtime import CaptureRuntime


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="citracer-agent")
    commands = root.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Run one node-local capture agent")
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--token-env", default="CITRACER_AGENT_TOKEN")

    check = commands.add_parser("check-config", help="Validate a node-agent config")
    check.add_argument("--config", type=Path, required=True)

    health = commands.add_parser("health", help="Check all configured node agents")
    health.add_argument("--nodes", type=Path, required=True)

    hardware = commands.add_parser(
        "refresh-hardware",
        help="Refresh the node-local hardware inventory for the configured cluster",
    )
    hardware.add_argument("--nodes", type=Path, required=True)
    hardware.add_argument("--out", type=Path, required=True)

    prepare = commands.add_parser(
        "prepare", help="Create per-node capture requests from live node identities"
    )
    prepare.add_argument("--nodes", type=Path, required=True)
    prepare.add_argument("--trace-token", required=True)
    prepare.add_argument("--gac-database", default="analytics")
    prepare.add_argument("--regional-database", default="app")
    prepare.add_argument("--interval-seconds", type=float, default=0.05)
    prepare.add_argument(
        "--activity-sampling",
        action="store_true",
        help="Add bounded pg_stat_activity sampling as secondary timing evidence",
    )
    prepare.add_argument("--ttl-seconds", type=float, default=900.0)
    prepare.add_argument(
        "--auto-explain-crosscheck",
        action="store_true",
        help="Collect auto_explain alongside the hook for a bounded parity check",
    )
    prepare.add_argument("--out", type=Path, required=True)

    start = commands.add_parser("start", help="Start one distributed capture")
    start.add_argument("--nodes", type=Path, required=True)
    start.add_argument("--request", type=Path, required=True)
    start.add_argument("--state", type=Path, required=True)

    stop = commands.add_parser("stop", help="Stop and download a distributed capture")
    stop.add_argument("--nodes", type=Path, required=True)
    stop.add_argument("--state", type=Path, required=True)
    stop.add_argument("--out", type=Path, required=True)
    stop.add_argument("--no-node-archives", action="store_true",
                      help="Keep the verified extracted files only, as in controller acquisitions")
    stop.add_argument(
        "--retain-remote",
        action="store_true",
        help="Keep node-local capture directories after a verified download",
    )

    assemble = commands.add_parser(
        "assemble", help="Assemble a Collector bundle from distributed node-agent output"
    )
    assemble.add_argument("--capture-root", type=Path, required=True)
    assemble.add_argument("--trace-token", required=True)
    assemble.add_argument(
        "--capture-membership-token",
        help=(
            "Optional bounded capture-window identity. Use this when several "
            "query trace IDs share one concurrent capture batch."
        ),
    )
    assemble.add_argument("--execution-context", type=Path)
    assemble.add_argument("--out", type=Path, required=True)

    compare = commands.add_parser(
        "compare-plans",
        help="Compare one hook plan with one auto_explain plan from the same execution",
    )
    compare.add_argument("--hook-artifact", type=Path, required=True)
    compare.add_argument("--auto-explain-artifact", type=Path, required=True)
    compare.add_argument("--out", type=Path, required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "check-config":
            config = load_agent_config(args.config)
            print(json.dumps({"status": "ok", "node_id": config.node_id}))
            return 0
        if args.command == "serve":
            return serve(args.config, token_env=args.token_env)
        if args.command == "assemble":
            context = read_object(args.execution_context) if args.execution_context else None
            bundle = assemble_trace_bundle(
                args.capture_root,
                trace_token=args.trace_token,
                capture_membership_token=args.capture_membership_token,
                execution_context=context,
            )
            write_json(args.out, bundle)
            print(args.out)
            return 0
        if args.command == "compare-plans":
            comparison = compare_plan_documents(
                single_plan_document(args.hook_artifact),
                single_plan_document(args.auto_explain_artifact),
            )
            write_json(args.out, comparison)
            print(args.out)
            return 0
        coordinator = DistributedCaptureCoordinator(load_endpoints(args.nodes))
        if args.command == "health":
            print(json.dumps(coordinator.health(), indent=2, sort_keys=True))
            return 0
        if args.command == "refresh-hardware":
            context = build_hardware_context(coordinator.hardware_inventory())
            write_json(args.out, context)
            print(args.out)
            return 0
        if args.command == "prepare":
            health = coordinator.health()
            requests = prepare_requests(
                health,
                trace_token=args.trace_token,
                gac_database=args.gac_database,
                regional_database=args.regional_database,
                interval_seconds=args.interval_seconds,
                ttl_seconds=args.ttl_seconds,
                activity_sampling=args.activity_sampling,
                auto_explain_crosscheck=args.auto_explain_crosscheck,
            )
            write_json(args.out, requests)
            print(args.out)
            return 0
        if args.command == "start":
            requests = read_object(args.request)
            clock_start_probes = coordinator.calibrate_clocks()
            results = coordinator.start(requests)
            state = {
                "schema_version": "citracer-distributed-capture-state-v1",
                "captures": {node: str(result["capture_id"]) for node, result in results.items()},
                "clock_start_probes": clock_start_probes,
            }
            write_json(args.state, state)
            print(args.state)
            return 0
        state = read_object(args.state)
        captures = state.get("captures")
        if not isinstance(captures, dict):
            raise ValueError("distributed capture state has no captures object")
        args.out.mkdir(parents=True, exist_ok=True)
        # The finish anchor belongs to SQL completion, even when downloads resume later.
        anchor = args.out / ".finish-clock.json"
        if anchor.exists():
            stored = read_object(anchor)
            if stored["captures"] != captures:
                raise ValueError("clock anchor belongs to a different capture")
            clock_alignment = stored["clock_alignment"]
        else:
            original = args.out.parent / "clock-alignment.json"
            if args.state.parent == args.out.parent and original.is_file():
                clock_alignment = read_object(original)
            else:
                clock_alignment = build_clock_alignment(
                    read_object_field(state, "clock_start_probes"),
                    coordinator.calibrate_clocks(tolerate_failures=True),
                )
            checkpoint.save_record(anchor, {"captures": captures, "clock_alignment": clock_alignment})
        manifest = coordinator.stop_and_collect(
            {str(node): str(capture_id) for node, capture_id in captures.items()},
            args.out,
            delete_remote=not args.retain_remote,
            retain_archives=not args.no_node_archives,
        )
        manifest["clock_alignment"] = clock_alignment
        checkpoint.save_record(args.out / "distributed-capture.json", manifest)
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0
    except (OSError, KeyError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"citracer-agent: {exc}", file=sys.stderr)
        return 1


def read_object_field(value: dict[str, Any], field: str) -> dict[str, Any]:
    result = value.get(field)
    if not isinstance(result, dict):
        raise ValueError(f"distributed capture state has no {field} object")
    return result


def serve(config_path: Path, *, token_env: str) -> int:
    config = load_agent_config(config_path)
    token = os.environ.get(token_env)
    if config.auth_required and not token:
        raise ValueError(f"authentication is required but {token_env} is unset")
    runtime = CaptureRuntime(config)
    server = AgentHTTPServer(runtime, token)

    def shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever()
    finally:
        runtime.close()
        server.server_close()
    return 0


def read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain one JSON object")
    return value


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def single_plan_document(path: Path) -> dict[str, Any]:
    payload = read_object(path)
    documents = payload.get("documents")
    if not isinstance(documents, list) or len(documents) != 1:
        count = len(documents) if isinstance(documents, list) else 0
        raise ValueError(f"{path} must contain exactly one selected plan, found {count}")
    document = documents[0]
    if not isinstance(document, dict):
        raise ValueError(f"{path} selected plan is not an object")
    return document


def prepare_requests(
    health: dict[str, Any],
    *,
    trace_token: str,
    gac_database: str,
    regional_database: str,
    interval_seconds: float,
    ttl_seconds: float,
    activity_sampling: bool = False,
    auto_explain_crosscheck: bool = False,
    capture_prefix: str | None = None,
) -> dict[str, Any]:
    requests: dict[str, Any] = {}
    batch_id = capture_prefix or uuid.uuid4().hex[:12]
    exact_worker_capture = exact_worker_capture_supported(health)
    for node_id, status in health.items():
        node = status.get("node") if isinstance(status, dict) else None
        if not isinstance(node, dict):
            raise ValueError(f"node health lacks identity: {node_id}")
        role = str(node.get("node_role") or "")
        if role in {"gac", "analytics", "analytics_client"}:
            mode = "gac"
            database = gac_database
        elif role in {"regional", "coordinator"}:
            mode = "regional"
            database = regional_database
        elif role == "worker":
            mode = "worker"
            database = regional_database
        else:
            raise ValueError(f"unsupported node role from health response: {role!r}")
        enabled = status.get("enabled_collectors") if isinstance(status, dict) else None
        collectors: list[dict[str, Any]] = [
            {"name": "clock"},
            {"name": "postgres_metadata", "options": {"database": database}},
        ]
        if activity_sampling:
            if not isinstance(enabled, list) or "postgres_activity" not in enabled:
                raise ValueError(
                    f"node {node_id} does not enable requested activity sampling"
                )
            collectors.append(
                {
                    "name": "postgres_activity",
                    "options": {
                        "mode": mode,
                        "database": database,
                        "interval_seconds": interval_seconds,
                    },
                }
            )
        hook_status = status.get("hook_capture") if isinstance(status, dict) else None
        hook_available = (
            bool(hook_status.get("available"))
            if isinstance(hook_status, dict)
            else isinstance(enabled, list) and "postgres_hook_events" in enabled
        )
        auto_explain_available = (
            isinstance(enabled, list) and "postgres_auto_explain" in enabled
        )
        if hook_available:
            activation = (
                "session_trace"
                if mode == "gac"
                else "session_trace"
                if mode == "regional"
                else "propagated_trace"
                if exact_worker_capture
                else "window_citus"
            )
            if isinstance(hook_status, dict):
                advertised_modes = hook_status.get("activation_modes")
                if (
                    isinstance(advertised_modes, list)
                    and activation not in advertised_modes
                ):
                    raise ValueError(
                        f"node {node_id} does not permit required hook activation "
                        f"mode {activation!r}"
                    )
            collectors.append(
                {
                    "name": "postgres_hook_events",
                    "options": {
                        "mode": mode,
                        "consume": True,
                        "activation": activation,
                        "database": database,
                    },
                }
            )
        if (not hook_available or auto_explain_crosscheck) and not auto_explain_available:
            raise ValueError(
                f"node {node_id} has no enabled plan collector for the requested capture"
            )
        if not hook_available or auto_explain_crosscheck:
            collectors.append(
                {
                    "name": "postgres_auto_explain",
                    "options": {"mode": mode, "source": "postgres"},
                }
            )
        requests[node_id] = {
            "capture_id": capture_id_for_node(batch_id, node_id),
            "trace_tokens": [trace_token],
            "ttl_seconds": ttl_seconds,
            "collectors": collectors,
        }
    return requests


def exact_worker_capture_supported(health: dict[str, Any]) -> bool:
    regional_capabilities: list[dict[str, Any]] = []
    worker_capabilities: list[dict[str, Any]] = []
    for status in health.values():
        if not isinstance(status, dict):
            continue
        node = status.get("node")
        hook = status.get("hook_capture")
        if not isinstance(node, dict):
            continue
        role = str(node.get("node_role") or "")
        if role not in {"regional", "coordinator", "worker"}:
            continue
        if not isinstance(hook, dict):
            return False
        capabilities = hook.get("capabilities")
        if not isinstance(capabilities, dict):
            return False
        if role in {"regional", "coordinator"}:
            regional_capabilities.append(capabilities)
        elif role == "worker":
            activation_modes = hook.get("activation_modes")
            if not isinstance(activation_modes, list) or "propagated_trace" not in activation_modes:
                return False
            worker_capabilities.append(capabilities)
    return bool(regional_capabilities and worker_capabilities) and all(
        bool(item.get("exact_citus_set_local_propagation"))
        for item in regional_capabilities
    ) and all(
        bool(item.get("exact_citus_trace_acceptance"))
        for item in worker_capabilities
    )


def capture_id_for_node(prefix: str, node_id: str) -> str:
    value = f"{prefix}--{node_id}"
    if len(value) <= 128:
        return value
    digest = hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:10]
    suffix = f"--{node_id[:24]}--{digest}"
    return prefix[: 128 - len(suffix)] + suffix


if __name__ == "__main__":
    raise SystemExit(main())
