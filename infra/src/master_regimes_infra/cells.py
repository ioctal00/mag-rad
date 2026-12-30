"""Isolated experimental cells next to the main topology.

A cell is a complete Citus + GAC deployment described by
``configs/cells/<cell-id>.yml``. Everything it owns at runtime lives under
``local/cells/<cell-id>/``: rendered inputs, one Terraform state, saved plans,
the Ansible inventory and group vars, and its own development CA. Nothing is
written to ``terraform/envs``, ``ansible/inventory/generated.json``,
``ansible/group_vars/all.yml`` or ``pki/``, which belong to the main topology.

Isolation is enforced at every layer, not only by convention:

* configuration: ``project_tag`` is always ``mrc-<cell-id>`` and must not occur
  in any other system or cell configuration;
* Terraform: a dedicated root (``terraform/cell``) with a per-cell state path
  and ``TF_DATA_DIR``; every plan is checked so that it only touches resources
  of this cell whose names carry the cell prefix, and the state lineage is
  pinned after the first apply;
* Ansible: the inventory carries ``infra_inventory_cell`` and the group vars
  ``infra_config_cell``; ``playbooks/infra-guard.yml`` stops any run where they
  differ from each other or from ``INFRA_CELL``;
* operations: cloud-changing commands require ``--confirm <cell-id>``, a saved
  plan whose inputs have not changed, and an exclusive per-cell lock.

A cell may place regions in different Vultr regions (geo-separated). Each such
region gets its own VPC with a fixed, non-overlapping ``vpc_v4_cidr``; the GAC
reaches its nodes over per-host WireGuard links that carry the nodes' private
VPC addresses, so every address the roles and Citracer use stays unchanged
(``playbooks/cell-wireguard.yml``).
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .render import build_render, load_yaml, validate_config, write_yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CELL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
CELL_SCHEMA = "master-regimes-infra-cell-v1"
MAIN_PROJECT_TAG = "master-regimes"
# Region keys that the cell Terraform root sets itself.
ROOT_MANAGED_TFVARS = {"existing_vpc_id", "existing_vpc_cidr", "logical_region"}
# Attributes that name a Vultr resource and must carry the cell prefix.
NAME_ATTRIBUTES = {
    "vultr_instance": "label",
    "vultr_bare_metal_server": "label",
    "vultr_ssh_key": "name",
    "vultr_vpc": "description",
    "vultr_firewall_group": "description",
    "vultr_load_balancer": "label",
}
PLAN_TTL_SECONDS = 3600
# The only deletions an apply plan may contain with --scale-down: surplus
# workers and the WireGuard rules of the remote workers that go with them.
SCALE_DOWN_DELETES = re.compile(
    r"\.(vultr_instance\.worker|vultr_firewall_rule\.analytics_wireguard_from_peers)\[\d+\]$"
)


class CellError(RuntimeError):
    """A cell operation was refused; the message says why."""


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


@dataclass(frozen=True)
class Cell:
    """Paths of one cell; nothing here touches the main topology."""

    cell_id: str
    root: Path = REPO_ROOT

    def __post_init__(self) -> None:
        if not CELL_ID_PATTERN.fullmatch(self.cell_id):
            raise CellError(
                f"invalid cell id {self.cell_id!r}: use 2-31 lowercase letters, digits or -"
            )

    @property
    def config(self) -> Path:
        return self.root / "configs" / "cells" / f"{self.cell_id}.yml"

    @property
    def project_tag(self) -> str:
        return f"mrc-{self.cell_id}"

    @property
    def workspace(self) -> Path:
        return self.root / "local" / "cells" / self.cell_id

    @property
    def manifest(self) -> Path:
        return self.workspace / "cell.json"

    @property
    def rendered(self) -> Path:
        return self.workspace / "rendered"

    @property
    def tf_root(self) -> Path:
        return self.root / "terraform" / "cell"

    @property
    def tf_dir(self) -> Path:
        return self.workspace / "terraform"

    @property
    def tf_data_dir(self) -> Path:
        return self.tf_dir / ".terraform"

    @property
    def tfvars(self) -> Path:
        return self.tf_dir / "cell.tfvars.json"

    @property
    def state(self) -> Path:
        return self.tf_dir / "terraform.tfstate"

    @property
    def plans(self) -> Path:
        return self.tf_dir / "plans"

    @property
    def inventory(self) -> Path:
        return self.workspace / "ansible" / "inventory.json"

    @property
    def group_vars(self) -> Path:
        return self.workspace / "ansible" / "group_vars" / "all.yml"

    @property
    def pki(self) -> Path:
        return self.workspace / "pki" / "dev-ca"

    @property
    def env_overlay(self) -> Path:
        base = os.environ.get(
            "MASTER_REGIMES_CELL_ENV_DIR",
            str(Path.home() / ".config" / "master-regimes-infra" / "cells"),
        )
        return Path(base) / f"{self.cell_id}.env"


# --------------------------------------------------------------------------
# Manifest and locking


def read_manifest(cell: Cell) -> dict[str, Any]:
    if not cell.manifest.is_file():
        raise CellError(
            f"cell {cell.cell_id} has no workspace yet; run: make cell-render CELL={cell.cell_id}"
        )
    document = json.loads(cell.manifest.read_text(encoding="utf-8"))
    if document.get("schema") != CELL_SCHEMA or document.get("cell_id") != cell.cell_id:
        raise CellError(f"{cell.manifest} does not belong to cell {cell.cell_id}")
    if document.get("project_tag") != cell.project_tag:
        raise CellError(f"{cell.manifest} has project_tag {document.get('project_tag')!r}")
    return document


def write_manifest(cell: Cell, document: dict[str, Any]) -> None:
    cell.manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = cell.manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(cell.manifest)


@contextlib.contextmanager
def cell_lock(cell: Cell) -> Iterator[None]:
    """One operator per cell: plan, apply and destroy never overlap."""
    cell.workspace.mkdir(parents=True, exist_ok=True)
    handle = (cell.workspace / ".lock").open("w")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CellError(f"another operation holds {cell.workspace / '.lock'}") from None
        yield
    finally:
        handle.close()


# --------------------------------------------------------------------------
# Validation


def other_project_tags(cell: Cell) -> dict[str, Path]:
    tags: dict[str, Path] = {}
    for directory in (cell.root / "configs" / "systems", cell.root / "configs" / "cells"):
        for path in sorted(directory.glob("*.yml")):
            if path.resolve() == cell.config.resolve():
                continue
            try:
                tag = load_yaml(path).get("project_tag")
            except Exception:  # noqa: BLE001 - unreadable examples do not own tags
                continue
            if tag:
                tags[str(tag)] = path
    return tags


def validate_cell(cell: Cell) -> tuple[int, list[str]]:
    """Check the general system rules and every isolation rule of a cell."""
    if not cell.config.is_file():
        return 1, [f"[FAIL] missing cell configuration {cell.config}"]
    system = load_yaml(cell.config)
    code, messages = validate_config(cell.config)
    failures = 1 if code else 0

    def ok(message: str) -> None:
        messages.append(f"[OK] {message}")

    def fail(message: str) -> None:
        nonlocal failures
        failures += 1
        messages.append(f"[FAIL] {message}")

    meta = system.get("cell") or {}
    if meta.get("id") == cell.cell_id:
        ok(f"cell.id matches file name: {cell.cell_id}")
    else:
        fail(f"cell.id must equal the file name {cell.cell_id!r}, got {meta.get('id')!r}")
    if system.get("system_id") == f"cell-{cell.cell_id}":
        ok(f"system_id: {system['system_id']}")
    else:
        fail(f"system_id must be cell-{cell.cell_id}")

    tag = system.get("project_tag")
    if tag == cell.project_tag:
        ok(f"project_tag {tag} cannot name main-topology resources")
    else:
        fail(f"project_tag must be {cell.project_tag}, got {tag!r}")
    taken = other_project_tags(cell)
    if tag in taken:
        fail(f"project_tag {tag} is already used by {taken[tag]}")
    if tag == MAIN_PROJECT_TAG:
        fail("project_tag equals the main topology tag")

    regions = system.get("regions") or {}
    analytics = system.get("global_analytics") or {}
    anchor = str(analytics.get("anchor_region", ""))
    if not analytics.get("enabled"):
        fail("a cell needs its own GAC: global_analytics.enabled must be true")
    if regions and next(iter(regions)) == anchor:
        ok(f"anchor region {anchor} owns the VPC and the GAC")
    else:
        fail("the first region must be global_analytics.anchor_region")
    for name, region in regions.items():
        if not re.fullmatch(r"[a-z][a-z0-9]*", name):
            fail(f"region name {name!r} must be lowercase letters and digits")
        if region.get("existing_vpc_id") or region.get("existing_vpc_cidr"):
            fail(f"region {name} must not reference an existing VPC; the cell creates its own")
    for message, passed in geo_separation_checks(system):
        (ok if passed else fail)(message)
    if (system.get("web_portal") or {}).get("enabled"):
        fail("web_portal must stay disabled in a cell")
    for name, tool in (system.get("tools") or {}).items():
        if isinstance(tool, dict) and tool.get("enabled"):
            fail(f"tools.{name} must stay disabled in a cell")

    baseline_ref = meta.get("baseline_system")
    if baseline_ref:
        baseline_path = cell.root / str(baseline_ref)
        if not baseline_path.is_file():
            fail(f"cell.baseline_system does not exist: {baseline_ref}")
        else:
            baseline = load_yaml(baseline_path)
            if baseline.get("postgres") == system.get("postgres"):
                ok(f"postgres settings equal {baseline_ref}")
            elif meta.get("allow_postgres_differences"):
                messages.append(f"[WARN] postgres settings differ from {baseline_ref} (allowed)")
            else:
                fail(
                    f"postgres settings differ from {baseline_ref}; "
                    "set cell.allow_postgres_differences to accept"
                )
    profile = (system.get("compute_profiles") or {}).get(system.get("active_profile"), {})
    plans = sorted(
        {
            profile.get(key)
            for key in ("coordinator_plan", "worker_plan", "analytics_plan")
            if profile.get(key)
        }
    )
    if plans:
        ok("compute plans: " + ", ".join(plans))
    return (1 if failures else 0), messages


# --------------------------------------------------------------------------
# Geo-separated regions


def anchor_vultr_region(system: dict[str, Any]) -> str:
    regions = system.get("regions") or {}
    if not regions:
        return ""
    return str(next(iter(regions.values())).get("vultr_region", ""))


def geo_separated_regions(system: dict[str, Any]) -> list[str]:
    """Regions outside the anchor's Vultr region; each needs its own VPC."""
    anchor = anchor_vultr_region(system)
    return [
        name
        for name, region in (system.get("regions") or {}).items()
        if str(region.get("vultr_region", "")) != anchor
    ]


def geo_separation_checks(system: dict[str, Any]) -> list[tuple[str, bool]]:
    """Rules for cells whose regions sit in different Vultr regions."""
    regions = system.get("regions") or {}
    remote = geo_separated_regions(system)
    if not remote:
        stray = [name for name, region in list(regions.items())[1:] if region.get("vpc_v4_cidr")]
        return [
            (f"vpc_v4_cidr on {name} is ignored: it shares the anchor VPC", False) for name in stray
        ]
    checks: list[tuple[str, bool]] = []
    analytics = system.get("global_analytics") or {}
    anchor = anchor_vultr_region(system)
    gac_region = str(analytics.get("vultr_region", anchor))
    checks.append(
        (
            f"GAC in anchor Vultr region {anchor}, attached to its VPC",
            gac_region == anchor and bool(analytics.get("attach_vpc")),
        )
    )
    networks: dict[str, ipaddress.IPv4Network] = {}
    for position, (name, region) in enumerate(regions.items()):
        needs_own = position == 0 or name in remote
        raw = region.get("vpc_v4_cidr")
        if not needs_own:
            if raw:
                checks.append(
                    (f"region {name} shares the anchor VPC; remove its vpc_v4_cidr", False)
                )
            continue
        try:
            network = ipaddress.IPv4Network(str(raw), strict=True)
        except ValueError:
            checks.append(
                (f"region {name} needs vpc_v4_cidr (private IPv4 network), got {raw!r}", False)
            )
            continue
        if not network.is_private or not 16 <= network.prefixlen <= 28:
            checks.append((f"region {name} vpc_v4_cidr {network} must be private, /16../28", False))
            continue
        clash = [other for other, net in networks.items() if net.overlaps(network)]
        if clash:
            checks.append(
                (f"region {name} vpc_v4_cidr {network} overlaps {', '.join(clash)}", False)
            )
            continue
        networks[name] = network
    if len(networks) == len(remote) + 1:
        placed = ", ".join(
            f"{name}={regions[name]['vultr_region']}:{net}" for name, net in networks.items()
        )
        checks.append((f"geo-separated VPCs with distinct private networks: {placed}", True))
    return checks


def wireguard_host_vars(inventory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Inventory variables for WireGuard links between the GAC and remote VPCs.

    The GAC is the hub. Every database node whose VPC differs from the GAC's
    becomes a spoke. Packets keep the private VPC addresses, so a spoke only
    needs to trust the GAC's private address as if it shared the VPC.
    """
    children = inventory.get("all", {}).get("children", {})
    hosts: dict[str, dict[str, Any]] = {}
    for group in children.values():
        hosts.update(group.get("hosts") or {})
    gac_names = sorted((children.get("analytics_clients") or {}).get("hosts") or {})
    if len(gac_names) != 1:
        return {}
    hub = hosts[gac_names[0]]
    spokes = sorted(
        name
        for name in (children.get("db_nodes") or {}).get("hosts") or {}
        if hosts[name].get("vpc_cidr") and hosts[name].get("vpc_cidr") != hub.get("vpc_cidr")
    )
    if not spokes:
        return {}
    gac_private = f"{hub['private_ip']}/32"
    result: dict[str, dict[str, Any]] = {gac_names[0]: {"wireguard_role": "hub"}}
    for name in spokes:
        result[name] = {
            "wireguard_role": "spoke",
            # Same trust and agent allowlist as a GAC inside the node's VPC.
            "postgresql_private_allowed_cidrs_extra": [gac_private],
            "citracer_agent_controller_cidr": gac_private,
        }
    return result


# --------------------------------------------------------------------------
# Rendering


def cell_tfvars(cell: Cell, system: dict[str, Any]) -> dict[str, Any]:
    tfvars_by_region, _ = build_render(system)
    stacks: dict[str, dict[str, Any]] = {}
    for name, values in tfvars_by_region.items():
        stack = {key: value for key, value in values.items() if key not in ROOT_MANAGED_TFVARS}
        if stack.pop("project_tag") != cell.project_tag:
            raise CellError("rendered project_tag does not match the cell")
        stack["region"] = name
        cidr = (system["regions"][name] or {}).get("vpc_v4_cidr")
        if cidr:
            network = ipaddress.IPv4Network(str(cidr), strict=True)
            stack["vpc_v4_subnet"] = str(network.network_address)
            stack["vpc_v4_subnet_mask"] = network.prefixlen
        stacks[name] = stack
    anchor_name = next(iter(stacks))
    return {
        "cell_id": cell.cell_id,
        "project_tag": cell.project_tag,
        "anchor": stacks.pop(anchor_name),
        "members": stacks,
    }


def cell_group_vars(cell: Cell, system: dict[str, Any]) -> dict[str, Any]:
    _, all_yml = build_render(system)
    values = copy.deepcopy(all_yml)
    pki = str(cell.pki)
    values.update(
        {
            # Checked against the inventory by playbooks/infra-guard.yml.
            "infra_config_cell": cell.cell_id,
            # Own CA and issued certificates; host names repeat between
            # topologies, so the main pki/ would hand out the wrong keys.
            "postgresql_tls_controller_dir": pki,
            "analytics_node_tls_ca_src": f"{pki}/ca.crt",
            "analytics_node_tls_ca_key_src": f"{pki}/ca.key",
            "analytics_node_tls_issued_dir": f"{pki}/issued",
            # Runs and traces name the cell they were captured on.
            "citracer_controller_server_id": cell.cell_id + "-{{ inventory_hostname }}",
        }
    )
    return values


def tf_input_files(cell: Cell) -> list[Path]:
    files = sorted(cell.tf_root.glob("*.tf")) + sorted(
        (cell.root / "terraform" / "modules").rglob("*")
    )
    files.append(cell.tf_root / ".terraform.lock.hcl")
    files.append(cell.tfvars)
    return [path for path in files if path.is_file()]


def tf_inputs_fingerprint(cell: Cell) -> str:
    digest = hashlib.sha256()
    for path in tf_input_files(cell):
        digest.update(str(path.relative_to(cell.root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def git_commit(root: Path) -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return None


def render_cell(cell: Cell) -> dict[str, Any]:
    code, messages = validate_cell(cell)
    if code:
        raise CellError(
            "cell configuration is invalid:\n"
            + "\n".join(m for m in messages if m.startswith("[FAIL]"))
        )
    system = load_yaml(cell.config)
    with cell_lock(cell):
        manifest = (
            read_manifest(cell)
            if cell.manifest.is_file()
            else {
                "schema": CELL_SCHEMA,
                "cell_id": cell.cell_id,
                "project_tag": cell.project_tag,
                "config": str(cell.config.relative_to(cell.root)),
                "created_at": now(),
                "state_lineage": None,
                "status": "rendered",
            }
        )
        from .render import render_config

        if cell.rendered.exists():
            shutil.rmtree(cell.rendered)
        render_config(system_path=cell.config, out_dir=cell.rendered)
        for directory in (cell.tf_dir, cell.plans, cell.group_vars.parent, cell.pki / "issued"):
            directory.mkdir(parents=True, exist_ok=True)
        for directory in (
            cell.workspace,
            cell.tf_dir,
            cell.workspace / "pki",
            cell.pki,
            cell.group_vars.parent.parent,
        ):
            directory.chmod(0o700)
        cell.tfvars.write_text(
            json.dumps(cell_tfvars(cell, system), indent=2) + "\n", encoding="utf-8"
        )
        cell.tfvars.chmod(0o600)
        write_yaml(cell.group_vars, cell_group_vars(cell, system))
        cell.group_vars.chmod(0o600)
        manifest["rendered"] = {
            "at": now(),
            "config_sha256": sha256_file(cell.config),
            "infra_commit": git_commit(cell.root),
            "regions": list(system["regions"]),
        }
        manifest.pop("last_plan", None)
        write_manifest(cell, manifest)
    return manifest


# --------------------------------------------------------------------------
# Terraform


def terraform_env(cell: Cell) -> dict[str, str]:
    env = dict(os.environ)
    env["TF_DATA_DIR"] = str(cell.tf_data_dir)
    env["TF_INPUT"] = "0"
    env["TF_IN_AUTOMATION"] = "1"
    env.setdefault(
        "TF_VAR_postgres_admin_password", env.get("MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD", "")
    )
    env.setdefault("TF_VAR_app_db_password", env.get("MASTER_REGIMES_APP_DB_PASSWORD", ""))
    return env


def terraform(cell: Cell, *args: str, capture: bool = False) -> str:
    command = ["terraform", f"-chdir={cell.tf_root}", *args]
    process = subprocess.run(
        command, env=terraform_env(cell), check=False, text=True, capture_output=capture
    )
    if process.returncode:
        detail = (process.stderr or "").strip() if capture else ""
        raise CellError(
            f"terraform {args[0]} failed for cell {cell.cell_id}"
            + (f":\n{detail}" if detail else "")
        )
    return process.stdout if capture else ""


def main_state_lineages(root: Path) -> set[str]:
    lineages: set[str] = set()
    for path in (root / "terraform" / "envs").glob("*/terraform.tfstate"):
        with contextlib.suppress(OSError, json.JSONDecodeError):
            lineages.add(json.loads(path.read_text(encoding="utf-8")).get("lineage", ""))
    marker = root / "local" / "state-ownership.json"
    if marker.is_file():
        for record in json.loads(marker.read_text(encoding="utf-8")).get("states", []):
            lineages.add(record.get("lineage", ""))
    lineages.discard("")
    return lineages


def check_state(cell: Cell, manifest: dict[str, Any]) -> str | None:
    """Return the current state lineage after checking it belongs to this cell."""
    if not cell.state.is_file():
        if manifest.get("state_lineage"):
            raise CellError(
                f"state {cell.state} is missing but the cell recorded lineage "
                f"{manifest['state_lineage']}"
            )
        return None
    state = json.loads(cell.state.read_text(encoding="utf-8"))
    lineage = state.get("lineage")
    if lineage in main_state_lineages(cell.root):
        raise CellError(
            "the cell state has the lineage of a main-topology state; refusing to continue"
        )
    expected = manifest.get("state_lineage")
    if expected and lineage != expected:
        raise CellError(f"state lineage {lineage} differs from the recorded {expected}")
    return lineage


def terraform_init(cell: Cell) -> None:
    terraform(cell, "init", "-input=false", "-reconfigure", f"-backend-config=path={cell.state}")


def check_plan(
    cell: Cell, plan: dict[str, Any], *, destroy: bool = False, scale_down: bool = False
) -> dict[str, Any]:
    """Refuse any plan that could touch something outside this cell.

    With ``scale_down`` an apply plan may also delete surplus workers and their
    WireGuard rules (lower ``worker_count``); every other deletion or
    replacement is still refused.
    """
    prefix = f"{cell.project_tag}-"
    problems: list[str] = []
    actions: Counter[str] = Counter()
    instances: Counter[str] = Counter()
    for change in plan.get("resource_changes", []):
        address = change.get("address", "")
        kinds = change.get("change", {}).get("actions", [])
        if kinds == ["no-op"] or kinds == ["read"]:
            continue
        if not (address.startswith("module.anchor.") or address.startswith("module.member[")):
            problems.append(f"{address}: outside the cell modules")
        removes = "delete" in kinds
        allowed_delete = scale_down and kinds == ["delete"] and SCALE_DOWN_DELETES.search(address)
        if removes and not destroy and not allowed_delete:
            problems.append(
                f"{address}: plan would {'replace' if 'create' in kinds else 'delete'} it"
            )
        if destroy and kinds != ["delete"]:
            problems.append(f"{address}: destroy plan contains {kinds}")
        attribute = NAME_ATTRIBUTES.get(change.get("type", ""))
        side = "before" if destroy or kinds == ["delete"] else "after"
        values = change.get("change", {}).get(side) or {}
        if attribute and not str(values.get(attribute, "")).startswith(prefix):
            problems.append(
                f"{address}: {attribute}={values.get(attribute)!r} lacks prefix {prefix}"
            )
        if change.get("type") in {"vultr_instance", "vultr_bare_metal_server"}:
            instances[str(values.get("plan"))] += 1
        actions["+".join(kinds)] += 1
    if problems:
        raise CellError("unsafe plan for cell " + cell.cell_id + ":\n  " + "\n  ".join(problems))
    return {"actions": dict(actions), "instances_by_plan": dict(instances)}


def vultr_hourly_costs(plans: list[str]) -> dict[str, float]:
    """Public Vultr price list; returns {} when it cannot be read."""
    if not plans:
        return {}
    try:
        with urllib.request.urlopen(
            "https://api.vultr.com/v2/plans?per_page=500", timeout=10
        ) as response:
            catalog = json.load(response)
    except Exception:  # noqa: BLE001 - the estimate is optional
        return {}
    costs = {}
    for item in catalog.get("plans", []):
        if item.get("id") in plans and item.get("hourly_cost") is not None:
            costs[item["id"]] = float(item["hourly_cost"])
        elif item.get("id") in plans and item.get("monthly_cost") is not None:
            costs[item["id"]] = round(float(item["monthly_cost"]) / 730, 4)
    return costs


def plan_cell(cell: Cell, *, destroy: bool = False, scale_down: bool = False) -> dict[str, Any]:
    manifest = read_manifest(cell)
    if not destroy and manifest.get("rendered", {}).get("config_sha256") != sha256_file(
        cell.config
    ):
        raise CellError(
            f"{cell.config.name} changed after rendering; run: make cell-render CELL={cell.cell_id}"
        )
    with cell_lock(cell):
        check_state(cell, manifest)
        terraform_init(cell)
        name = "destroy" if destroy else "apply"
        plan_file = cell.plans / f"{name}.tfplan"
        args = [
            "plan",
            "-input=false",
            "-lock-timeout=60s",
            f"-var-file={cell.tfvars}",
            f"-out={plan_file}",
        ]
        if destroy:
            args.insert(1, "-destroy")
        terraform(cell, *args)
        plan = json.loads(terraform(cell, "show", "-json", str(plan_file), capture=True))
        (cell.plans / f"{name}.plan.txt").write_text(
            terraform(cell, "show", "-no-color", str(plan_file), capture=True), encoding="utf-8"
        )
        summary = check_plan(cell, plan, destroy=destroy, scale_down=scale_down)
        costs = vultr_hourly_costs(list(summary["instances_by_plan"]))
        if costs and not destroy:
            summary["estimated_usd_per_hour"] = round(
                sum(
                    costs.get(plan_id, 0.0) * count
                    for plan_id, count in summary["instances_by_plan"].items()
                ),
                3,
            )
        record = {
            "kind": name,
            "at": now(),
            "plan_file": str(plan_file.relative_to(cell.workspace)),
            "plan_sha256": sha256_file(plan_file),
            "inputs_sha256": tf_inputs_fingerprint(cell),
            "summary": summary,
            "scale_down": scale_down,
        }
        manifest["last_plan"] = record
        write_manifest(cell, manifest)
    return record


def require_confirmation(cell: Cell, confirm: str | None, action: str) -> None:
    if confirm != cell.cell_id:
        raise CellError(f"{action} changes cloud resources; repeat with CONFIRM={cell.cell_id}")


def fresh_plan(cell: Cell, manifest: dict[str, Any], kind: str) -> Path:
    record = manifest.get("last_plan") or {}
    if record.get("kind") != kind:
        target = "cell-destroy-plan" if kind == "destroy" else "cell-plan"
        raise CellError(f"no saved {kind} plan; run: make {target} CELL={cell.cell_id}")
    plan_file = cell.workspace / record["plan_file"]
    if not plan_file.is_file() or sha256_file(plan_file) != record["plan_sha256"]:
        raise CellError("the saved plan is missing or was modified; plan again")
    if record["inputs_sha256"] != tf_inputs_fingerprint(cell):
        raise CellError("Terraform code or cell variables changed after the plan; plan again")
    age = datetime.now(UTC) - datetime.fromisoformat(record["at"].replace("Z", "+00:00"))
    if age.total_seconds() > PLAN_TTL_SECONDS:
        raise CellError("the saved plan is older than one hour; plan again")
    return plan_file


def apply_cell(cell: Cell, confirm: str | None) -> dict[str, Any]:
    require_confirmation(cell, confirm, "apply")
    manifest = read_manifest(cell)
    plan_file = fresh_plan(cell, manifest, "apply")
    with cell_lock(cell):
        check_state(cell, manifest)
        terraform_init(cell)
        manifest["status"] = "applying"
        write_manifest(cell, manifest)
        try:
            terraform(cell, "apply", "-input=false", "-lock-timeout=60s", str(plan_file))
        finally:
            lineage = (
                json.loads(cell.state.read_text(encoding="utf-8")).get("lineage")
                if cell.state.is_file()
                else None
            )
            if lineage and not manifest.get("state_lineage"):
                manifest["state_lineage"] = lineage
            manifest["last_plan"] = None
            write_manifest(cell, manifest)
        manifest["status"] = "applied"
        manifest["applied_at"] = now()
        write_manifest(cell, manifest)
        write_inventory(cell)
    return manifest


def destroy_cell(cell: Cell, confirm: str | None) -> dict[str, Any]:
    require_confirmation(cell, confirm, "destroy")
    manifest = read_manifest(cell)
    plan_file = fresh_plan(cell, manifest, "destroy")
    with cell_lock(cell):
        check_state(cell, manifest)
        terraform_init(cell)
        manifest["status"] = "destroying"
        write_manifest(cell, manifest)
        terraform(cell, "apply", "-input=false", "-lock-timeout=60s", str(plan_file))
        manifest["status"] = "destroyed"
        manifest["destroyed_at"] = now()
        manifest["last_plan"] = None
        write_manifest(cell, manifest)
        if cell.inventory.exists():
            cell.inventory.rename(cell.inventory.with_suffix(".destroyed.json"))
    return manifest


# --------------------------------------------------------------------------
# Inventory and hosts


def load_inventory_builder(root: Path) -> Any:
    path = root / "ansible" / "inventory" / "terraform_inventory.py"
    spec = importlib.util.spec_from_file_location("terraform_inventory", path)
    if not spec or not spec.loader:
        raise CellError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cell_outputs(cell: Cell) -> dict[str, Any]:
    terraform_init(cell)
    return json.loads(terraform(cell, "output", "-json", capture=True) or "{}")


def inventory_from_outputs(cell: Cell, outputs: dict[str, Any]) -> dict[str, Any]:
    if outputs.get("project_tag", {}).get("value") != cell.project_tag:
        raise CellError("Terraform outputs do not belong to this cell")
    regions = outputs.get("regions", {}).get("value") or {}
    wrapped = {
        name: {key: {"value": value} for key, value in fields.items()}
        for name, fields in regions.items()
    }
    builder = load_inventory_builder(cell.root)
    inventory = builder.build_inventory(wrapped, cell_id=cell.cell_id)
    extra = wireguard_host_vars(inventory)
    for group in inventory["all"]["children"].values():
        for name, hostvars in (group.get("hosts") or {}).items():
            hostvars.update(extra.get(name, {}))
    return inventory


def write_inventory(cell: Cell) -> dict[str, Any]:
    read_manifest(cell)
    if not cell.state.is_file():
        raise CellError(f"cell {cell.cell_id} has no Terraform state; nothing to inventory")
    inventory = inventory_from_outputs(cell, cell_outputs(cell))
    cell.inventory.parent.mkdir(parents=True, exist_ok=True)
    cell.inventory.write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    cell.inventory.chmod(0o600)
    return inventory


def cell_hosts(cell: Cell) -> list[str]:
    inventory = json.loads(cell.inventory.read_text(encoding="utf-8"))
    hosts = {}
    for group in inventory["all"]["children"].values():
        for name, values in (group.get("hosts") or {}).items():
            hosts[name] = values["ansible_host"]
    return sorted(set(hosts.values()))


def wait_for_hosts(cell: Cell) -> None:
    hosts = cell_hosts(cell)
    if not hosts:
        raise CellError("the cell inventory has no hosts")
    for script in ("wait_for_ssh_hosts.sh", "wait_for_cloud_init_hosts.sh"):
        subprocess.run([str(cell.root / "common-scripts" / script), *hosts], check=True)


def gac_endpoint(cell: Cell) -> tuple[str, str]:
    inventory = json.loads(cell.inventory.read_text(encoding="utf-8"))
    hosts = inventory["all"]["children"].get("analytics_clients", {}).get("hosts", {})
    if len(hosts) != 1:
        raise CellError("expected exactly one GAC host in the cell inventory")
    host = next(iter(hosts.values()))
    return host["ansible_host"], host.get("private_ip") or host["ansible_host"]


# --------------------------------------------------------------------------
# Listing


def list_cells(root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    rows = []
    for path in sorted((root / "configs" / "cells").glob("*.yml")):
        cell = Cell(path.stem, root)
        row: dict[str, Any] = {"cell_id": cell.cell_id, "status": "not rendered"}
        if cell.manifest.is_file():
            manifest = read_manifest(cell)
            row["status"] = manifest.get("status")
            row["resources"] = state_resource_count(cell)
            plan = manifest.get("last_plan") or {}
            if plan.get("summary", {}).get("estimated_usd_per_hour") is not None:
                row["estimated_usd_per_hour"] = plan["summary"]["estimated_usd_per_hour"]
        rows.append(row)
    return rows


def state_resource_count(cell: Cell) -> int:
    if not cell.state.is_file():
        return 0
    state = json.loads(cell.state.read_text(encoding="utf-8"))
    return sum(
        len(resource.get("instances", []))
        for resource in state.get("resources", [])
        if resource.get("mode") == "managed"
    )


def status(cell: Cell) -> dict[str, Any]:
    manifest = read_manifest(cell)
    result = {
        "cell_id": cell.cell_id,
        "status": manifest.get("status"),
        "project_tag": cell.project_tag,
        "workspace": str(cell.workspace),
        "state_lineage": manifest.get("state_lineage"),
        "managed_resources": state_resource_count(cell),
        "rendered": manifest.get("rendered"),
        "last_plan": manifest.get("last_plan"),
    }
    if cell.inventory.is_file():
        inventory = json.loads(cell.inventory.read_text(encoding="utf-8"))
        result["hosts"] = {
            name: values["ansible_host"]
            for name, values in sorted(
                (name, values)
                for group in ("coordinators", "workers", "analytics_clients")
                for name, values in inventory["all"]["children"]
                .get(group, {})
                .get("hosts", {})
                .items()
            )
        }
    return result


# --------------------------------------------------------------------------
# Command line


def load_environment(cell: Cell) -> None:
    """Load the main env file and then the cell overlay, as BASH_ENV does for make.

    Values are never printed. A shell that already exports INFRA_CELL for a
    different cell is refused, so one terminal cannot drive two cells.
    """
    active = os.environ.get("INFRA_CELL", "")
    if active and active != cell.cell_id:
        raise CellError(
            f"INFRA_CELL={active} is set in this shell but the command targets {cell.cell_id}"
        )
    script = cell.root / "common-scripts" / "cell_bash_env.sh"
    env = dict(os.environ, INFRA_CELL=cell.cell_id)
    output = subprocess.run(
        ["bash", "-c", 'source "$1" >/dev/null && env -0', "cell-env", str(script)],
        env=env,
        check=True,
        capture_output=True,
    ).stdout
    for item in output.split(b"\0"):
        key, _, value = item.decode("utf-8", "surrogateescape").partition("=")
        if key and not key.startswith("BASH_FUNC_"):
            os.environ[key] = value


def print_json(value: Any) -> None:
    print(json.dumps(value, indent=2))


def run_command(
    command: str,
    cell_id: str | None,
    confirm: str | None = None,
    port: int = 8752,
    scale_down: bool = False,
) -> int:
    if command == "list":
        print_json(list_cells())
        return 0
    if not cell_id:
        raise CellError("CELL=<cell-id> is required")
    cell = Cell(cell_id)
    if command == "validate":
        code, messages = validate_cell(cell)
        print("\n".join(messages))
        return code
    if command == "render":
        manifest = render_cell(cell)
        print(f"Rendered cell {cell.cell_id} into {cell.workspace}")
        print_json(manifest["rendered"])
        return 0
    if command in {"plan", "destroy-plan"}:
        record = plan_cell(cell, destroy=command == "destroy-plan", scale_down=scale_down)
        print(f"Saved plan: {cell.workspace / record['plan_file']}")
        print(f"Readable plan: {cell.plans / (record['kind'] + '.plan.txt')}")
        print_json(record["summary"])
        action = "apply" if record["kind"] == "apply" else "destroy"
        print(f"Next, after review: make cell-{action} CELL={cell.cell_id} CONFIRM={cell.cell_id}")
        return 0
    if command == "apply":
        apply_cell(cell, confirm)
        print(f"Applied cell {cell.cell_id}; inventory: {cell.inventory}")
        return 0
    if command == "destroy":
        destroy_cell(cell, confirm)
        print(f"Destroyed cell {cell.cell_id}; the workspace and empty state stay as a record")
        return 0
    if command == "inventory":
        inventory = write_inventory(cell)
        hosts = {
            name: len(group.get("hosts", {}))
            for name, group in inventory["all"]["children"].items()
        }
        print(f"Wrote {cell.inventory}")
        print_json(hosts)
        return 0
    if command == "wait":
        wait_for_hosts(cell)
        return 0
    if command == "check":
        manifest = read_manifest(cell)
        check_state(cell, manifest)
        print(f"Cell {cell.cell_id} workspace verified")
        return 0
    if command == "status":
        print_json(status(cell))
        return 0
    if command == "tunnel":
        public, private = gac_endpoint(cell)
        key = os.environ.get("MASTER_REGIMES_SSH_PRIVATE_KEY_FILE")
        if not key:
            raise CellError("MASTER_REGIMES_SSH_PRIVATE_KEY_FILE is required")
        print(
            f"Cell {cell.cell_id} controller on http://127.0.0.1:{port} (Ctrl-C closes the tunnel)",
            flush=True,
        )
        os.execvp(
            "ssh",
            [
                "ssh",
                "-N",
                "-L",
                f"127.0.0.1:{port}:{private}:8750",
                "-i",
                key,
                "-o",
                "BatchMode=yes",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "ServerAliveInterval=30",
                f"root@{public}",
            ],
        )
    raise CellError(f"unknown cell command {command!r}")


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="master-regimes-infra cell", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "command",
        choices=(
            "list",
            "validate",
            "render",
            "plan",
            "apply",
            "inventory",
            "wait",
            "check",
            "status",
            "destroy-plan",
            "destroy",
            "tunnel",
        ),
    )
    parser.add_argument("cell_id", nargs="?")
    parser.add_argument("--confirm")
    parser.add_argument("--port", type=int, default=8752)
    parser.add_argument(
        "--scale-down",
        action="store_true",
        help="plan: also allow deleting surplus workers and their WireGuard rules",
    )
    args = parser.parse_args(argv)
    try:
        if args.cell_id:
            load_environment(Cell(args.cell_id))
        return run_command(args.command, args.cell_id, args.confirm, args.port, args.scale_down)
    except CellError as exc:
        print(f"cell: {exc}", file=sys.stderr)
        return 2
