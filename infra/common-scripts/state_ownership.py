#!/usr/bin/env python3
"""Adopt a local Terraform state snapshot without contacting a provider.

The source remains an archive. Detect subsequent use of that archive before
the new checkout operates, instead of silently forking infrastructure ownership.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def adopt(source: Path, root: Path = ROOT) -> dict:
    source = source.resolve()
    marker = root / "local/state-ownership.json"
    if source == root.resolve() or marker.exists():
        raise ValueError("Destination already owns state, or source equals destination")
    states = sorted((source / "terraform/envs").glob("*/terraform.tfstate"))
    if not states:
        raise ValueError("No local state found; remote backends require their own migration")
    records = []
    copies = []
    for path in states:
        data = json.loads(path.read_text())
        if not data.get("lineage") or not isinstance(data.get("resources"), list):
            raise ValueError("Invalid local Terraform state")
        relative = path.relative_to(source)
        if not (root / relative.parent / "main.tf").exists():
            raise ValueError(f"No imported Terraform configuration for {relative.parent}")
        records.append({"path": str(relative), "source_sha256": digest(path),
                        "lineage": data["lineage"], "serial": data.get("serial")})
        for name in ("terraform.tfstate", "terraform.tfvars", ".terraform.lock.hcl"):
            candidate = path.parent / name
            if candidate.is_file():
                copies.append(candidate)
    for relative in ("ansible/group_vars/all.yml", "ansible/inventory/generated.json"):
        if (source / relative).is_file():
            copies.append(source / relative)
    copies.extend(p for p in (source / "pki").rglob("*") if p.is_file())
    for path in copies:
        if (root / path.relative_to(source)).exists():
            raise ValueError(f"Refusing to overwrite {path.relative_to(source)}")
    for path in copies:
        dest = root / path.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        dest.chmod(0o600)
    # A concurrently changed source must not produce an ownership marker.
    for record in records:
        if digest(source / record["path"]) != record["source_sha256"]:
            raise ValueError("Source state changed during adoption; inspect copied files")
    document = {"source_archive": str(source), "states": records}
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(document, indent=2) + "\n")
    marker.chmod(0o600)
    return document


def init_fresh(root: Path = ROOT) -> dict:
    marker = root / "local/state-ownership.json"
    if marker.exists():
        raise ValueError("State ownership is already configured; refusing to overwrite")
    existing_states = sorted((root / "terraform/envs").glob("*/terraform.tfstate"))
    if existing_states:
        raise ValueError("Existing local Terraform state found; use adopt or inspect state")
    document = {"mode": "fresh", "states": []}
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(document, indent=2) + "\n")
    marker.chmod(0o600)
    return document


def check(root: Path = ROOT) -> None:
    marker = root / "local/state-ownership.json"
    if not marker.is_file():
        raise ValueError(
            "State ownership is not configured; run `make state-init-fresh` for a new installation or see infra/README.md"
        )
    document = json.loads(marker.read_text())
    if document.get("mode") == "fresh":
        return
    if not document.get("states"):
        raise ValueError("Ownership manifest has no states")
    for record in document["states"]:
        current = root / record["path"]
        if not current.is_file() or json.loads(current.read_text()).get("lineage") != record["lineage"]:
            raise ValueError("Owned local state is missing or its lineage changed")
        archived = Path(document["source_archive"]) / record["path"]
        if archived.exists() and digest(archived) != record["source_sha256"]:
            raise ValueError("Archived state changed after adoption; reconcile before continuing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("adopt", "check", "init-fresh"))
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "adopt":
            if not args.source:
                parser.error("adopt requires --source")
            result = adopt(args.source)
            print(f"Adopted {len(result['states'])} local states; no provider calls")
        elif args.action == "init-fresh":
            init_fresh()
            print("Initialized fresh local state ownership; no provider calls")
        else:
            check()
            print("State ownership verified")
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
