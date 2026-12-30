#!/usr/bin/env python3
"""Package controller source and every asset referenced by its trace catalog."""

from __future__ import annotations

import argparse
import json
import tarfile
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = args.source_root.resolve()
    catalog = args.catalog.resolve()
    if not catalog.is_relative_to(root):
        raise SystemExit("trace catalog must be inside the Citracer source tree")

    document = json.loads(catalog.read_text(encoding="utf-8"))
    if document.get("schema_version") != "citracer-trace-catalog-v1":
        raise SystemExit("unsupported trace catalog schema")

    assets = {catalog, root / "src" / "citracer"}
    for collection in ("query_templates", "examples"):
        for item in document.get(collection, []):
            for key in ("sql_path", "trace_path"):
                value = item.get(key)
                if not value:
                    continue
                path = (catalog.parent / value).resolve()
                if not path.is_relative_to(root):
                    raise SystemExit(f"catalog asset escapes source tree: {path}")
                if not path.is_file():
                    raise SystemExit(f"catalog asset does not exist: {path}")
                assets.add(path)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(args.output, "w:gz") as archive:
        for path in sorted(assets, key=lambda item: str(item)):
            archive.add(
                path,
                arcname=path.relative_to(root),
                recursive=True,
                filter=_exclude_generated_python_files,
            )
    return 0


def _exclude_generated_python_files(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    path = Path(info.name)
    if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
        return None
    return info


if __name__ == "__main__":
    raise SystemExit(main())
