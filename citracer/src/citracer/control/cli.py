from __future__ import annotations

import argparse
import json
import os
import signal
import threading
from pathlib import Path
from typing import Any

from citracer.control.config import load_controller_config
from citracer.control.http import ControllerHTTPServer
from citracer.control.runtime import ControllerRuntime


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="citracer-server")
    commands = root.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the central Citracer API")
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--token-env", default="CITRACER_SERVER_TOKEN")
    check = commands.add_parser("check-config", help="Validate central server config")
    check.add_argument("--config", type=Path, required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    config = load_controller_config(args.config)
    if args.command == "check-config":
        print(
            json.dumps(
                {
                    "status": "ok",
                    "server_id": config.server_id,
                    "targets": [item.target_id for item in config.targets],
                }
            )
        )
        return 0
    token = os.environ.get(args.token_env)
    if config.auth_required and not token:
        raise SystemExit(f"authentication is required but {args.token_env} is unset")
    runtime = ControllerRuntime(config)
    server = ControllerHTTPServer(runtime, token)

    def shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

