#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from citracer.control.catalog_builder import (
    build_latest_trace_catalog,
    build_trace_catalog,
    relocate_trace_catalog,
    write_trace_catalog,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a Citracer example catalog that references campaign trace artifacts."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--index", type=Path, help="Path to modern-trace-index.json")
    source.add_argument(
        "--campaign-root",
        type=Path,
        help="Directory whose newest valid trace per panel execution should be selected",
    )
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--base-catalog", type=Path)
    parser.add_argument("--deployment-run-store", type=Path)
    parser.add_argument("--deployment-source-root", type=Path)
    parser.add_argument("--deployment-install-root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    deployment_options = (
        args.deployment_run_store,
        args.deployment_source_root,
        args.deployment_install_root,
    )
    if any(deployment_options) and not all(deployment_options):
        parser.error(
            "--deployment-run-store, --deployment-source-root and "
            "--deployment-install-root must be used together"
        )

    if args.index:
        catalog = build_trace_catalog(
            args.index.resolve(),
            args.panel.resolve(),
            base_catalog_path=args.base_catalog.resolve() if args.base_catalog else None,
        )
        source_label = str(args.index.resolve().parents[1])
    else:
        catalog = build_latest_trace_catalog(
            args.campaign_root.resolve(),
            args.panel.resolve(),
            base_catalog_path=args.base_catalog.resolve() if args.base_catalog else None,
        )
        source_label = str(args.campaign_root.resolve())
    if args.deployment_run_store:
        catalog = relocate_trace_catalog(
            catalog,
            local_source_root=args.deployment_source_root,
            installed_source_root=args.deployment_install_root,
            run_store_root=args.deployment_run_store,
        )
    write_trace_catalog(catalog, args.output.resolve())
    print(f"Built {len(catalog['examples'])} examples from {source_label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
