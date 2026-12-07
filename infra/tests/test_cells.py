from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from master_regimes_infra import cells
from master_regimes_infra.cells import Cell, CellError

REPO_ROOT = Path(__file__).resolve().parents[1]
CELL_ID = "eu-us-gac-2c"
ENV = {
    "MASTER_REGIMES_SSH_PUBLIC_KEY": "ssh-ed25519 test-key",
    "MASTER_REGIMES_SSH_PRIVATE_KEY_FILE": "/tmp/test-key",
    "MASTER_REGIMES_ADMIN_IPV4_CIDRS": "198.51.100.10/32",
    "MASTER_REGIMES_WEB_IPV4_CIDRS": "198.51.100.10/32",
    "MASTER_REGIMES_DATABASE_CLIENT_IPV4_CIDRS": "198.51.100.10/32",
    "MASTER_REGIMES_GAC_PUBLIC_ACCESS_CIDRS": "198.51.100.10/32",
}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the versioned inputs; nothing of the real workspace is touched."""
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    for relative in ("configs/systems", "configs/cells", "terraform/cell", "terraform/modules"):
        shutil.copytree(REPO_ROOT / relative, tmp_path / relative)
    inventory = tmp_path / "ansible" / "inventory"
    inventory.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "ansible/inventory/terraform_inventory.py", inventory)
    return tmp_path


def edit_config(root: Path, change) -> None:
    path = root / "configs" / "cells" / f"{CELL_ID}.yml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(config)
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def test_cell_renders_only_into_its_own_workspace(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    code, messages = cells.validate_cell(cell)
    assert code == 0, messages

    cells.render_cell(cell)

    tfvars = json.loads(cell.tfvars.read_text(encoding="utf-8"))
    assert tfvars["project_tag"] == "mrc-eu-us-gac-2c"
    assert tfvars["anchor"]["region"] == "eu"
    assert list(tfvars["members"]) == ["us"]
    for stack in (tfvars["anchor"], *tfvars["members"].values()):
        assert not set(stack) & cells.ROOT_MANAGED_TFVARS
        assert stack["coordinator_plan"] == stack["worker_plan"] == "vhf-2c-2gb"
        assert stack["worker_count"] == 2
    assert tfvars["anchor"]["global_analytics_client_enabled"] is True
    assert tfvars["anchor"]["global_analytics_client_plan"] == "vhf-2c-2gb"

    group_vars = yaml.safe_load(cell.group_vars.read_text(encoding="utf-8"))
    assert group_vars["infra_config_cell"] == CELL_ID
    for key in (
        "postgresql_tls_controller_dir",
        "analytics_node_tls_ca_src",
        "analytics_node_tls_ca_key_src",
        "analytics_node_tls_issued_dir",
    ):
        assert group_vars[key].startswith(str(cell.workspace / "pki"))
    assert group_vars["citracer_controller_server_id"].startswith(f"{CELL_ID}-")

    # Main-topology inputs are never written by a cell.
    assert not (root / "ansible" / "group_vars").exists()
    assert not (root / "terraform" / "envs").exists()
    assert not (root / "pki").exists()
    manifest = json.loads(cell.manifest.read_text(encoding="utf-8"))
    assert manifest["status"] == "rendered" and manifest["state_lineage"] is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c.update(project_tag="master-regimes"), "project_tag must be mrc-eu-us-gac-2c"),
        (lambda c: c["postgres"].update(max_connections=500), "postgres settings differ"),
        (
            lambda c: c["regions"]["us"].update(existing_vpc_id="vpc-main"),
            "must not reference an existing VPC",
        ),
        (lambda c: c["web_portal"].update(enabled=True), "web_portal must stay disabled"),
        (lambda c: c["global_analytics"].update(enabled=False), "needs its own GAC"),
        (lambda c: c["cell"].update(id="other"), "cell.id must equal the file name"),
    ],
)
def test_validation_rejects_shared_or_drifting_settings(root: Path, change, message: str) -> None:
    edit_config(root, change)
    code, messages = cells.validate_cell(Cell(CELL_ID, root))
    assert code == 1
    assert any(message in line for line in messages if line.startswith("[FAIL]")), messages


def test_validation_rejects_a_project_tag_used_by_another_cell(root: Path) -> None:
    source = root / "configs" / "cells" / f"{CELL_ID}.yml"
    shutil.copy2(source, root / "configs" / "cells" / "copy-cell.yml")
    code, messages = cells.validate_cell(Cell("copy-cell", root))
    assert code == 1
    assert any("already used by" in line for line in messages)


def test_render_refuses_an_invalid_cell(root: Path) -> None:
    edit_config(root, lambda c: c.update(project_tag="master-regimes"))
    with pytest.raises(CellError, match="invalid"):
        cells.render_cell(Cell(CELL_ID, root))


def change(address: str, kind: str, actions: list[str], **after) -> dict:
    return {
        "address": address,
        "type": kind,
        "change": {"actions": actions, "after": after, "before": after},
    }


def test_plan_check_accepts_only_prefixed_cell_resources(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    good = {
        "resource_changes": [
            change(
                "module.anchor.vultr_vpc.main[0]",
                "vultr_vpc",
                ["create"],
                description="mrc-eu-us-gac-2c-eu-vpc",
            ),
            change(
                'module.member["us"].vultr_instance.worker[0]',
                "vultr_instance",
                ["create"],
                label="mrc-eu-us-gac-2c-us-worker-1",
                plan="vhf-2c-2gb",
            ),
            change("module.anchor.vultr_firewall_rule.db_ssh", "vultr_firewall_rule", ["create"]),
        ]
    }
    summary = cells.check_plan(cell, good)
    assert summary == {"actions": {"create": 3}, "instances_by_plan": {"vhf-2c-2gb": 1}}

    bad_cases = [
        (
            change(
                "vultr_instance.stray", "vultr_instance", ["create"], label="mrc-eu-us-gac-2c-x"
            ),
            "outside",
        ),
        (
            change(
                "module.anchor.vultr_instance.coordinator[0]",
                "vultr_instance",
                ["create"],
                label="master-regimes-eu-coord",
            ),
            "lacks prefix",
        ),
        (
            change(
                "module.anchor.vultr_instance.coordinator[0]",
                "vultr_instance",
                ["delete", "create"],
                label="mrc-eu-us-gac-2c-eu-coord",
            ),
            "replace",
        ),
    ]
    for bad, reason in bad_cases:
        with pytest.raises(CellError, match=reason):
            cells.check_plan(cell, {"resource_changes": [bad]})

    destroy = {
        "resource_changes": [
            change(
                "module.anchor.vultr_vpc.main[0]",
                "vultr_vpc",
                ["delete"],
                description="mrc-eu-us-gac-2c-eu-vpc",
            )
        ]
    }
    assert cells.check_plan(cell, destroy, destroy=True)["actions"] == {"delete": 1}
    with pytest.raises(CellError, match="destroy plan contains"):
        cells.check_plan(cell, good, destroy=True)


def write_state(path: Path, lineage: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"lineage": lineage, "serial": 1, "resources": []}), encoding="utf-8"
    )


def test_state_must_not_come_from_the_main_topology(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    cells.render_cell(cell)
    write_state(root / "terraform" / "envs" / "eu" / "terraform.tfstate", "main-lineage")

    write_state(cell.state, "main-lineage")
    with pytest.raises(CellError, match="main-topology"):
        cells.check_state(cell, cells.read_manifest(cell))

    write_state(cell.state, "cell-lineage")
    manifest = cells.read_manifest(cell)
    assert cells.check_state(cell, manifest) == "cell-lineage"
    manifest["state_lineage"] = "recorded-lineage"
    with pytest.raises(CellError, match="differs from the recorded"):
        cells.check_state(cell, manifest)

    cell.state.unlink()
    with pytest.raises(CellError, match="missing"):
        cells.check_state(cell, manifest)


def test_saved_plan_is_rejected_after_inputs_change(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    cells.render_cell(cell)
    plan_file = cell.plans / "apply.tfplan"
    plan_file.write_bytes(b"plan")
    manifest = cells.read_manifest(cell)
    manifest["last_plan"] = {
        "kind": "apply",
        "at": cells.now(),
        "plan_file": str(plan_file.relative_to(cell.workspace)),
        "plan_sha256": cells.sha256_file(plan_file),
        "inputs_sha256": cells.tf_inputs_fingerprint(cell),
    }
    assert cells.fresh_plan(cell, manifest, "apply") == plan_file
    with pytest.raises(CellError, match="no saved destroy plan"):
        cells.fresh_plan(cell, manifest, "destroy")

    tfvars = json.loads(cell.tfvars.read_text(encoding="utf-8"))
    tfvars["anchor"]["worker_count"] = 3
    cell.tfvars.write_text(json.dumps(tfvars), encoding="utf-8")
    with pytest.raises(CellError, match="changed after the plan"):
        cells.fresh_plan(cell, manifest, "apply")
    with pytest.raises(CellError, match="CONFIRM"):
        cells.require_confirmation(cell, "eu-us-gac", "apply")


def test_inventory_marks_the_cell_and_rejects_foreign_outputs(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    region = {
        "region": "ams",
        "vpc_cidr": "10.9.0.0/20",
        "coordinator_public_ip": "198.51.100.1",
        "coordinator_private_ip": "10.9.0.3",
        "worker_public_ips": ["198.51.100.2", "198.51.100.3"],
        "worker_private_ips": ["10.9.0.4", "10.9.0.5"],
        "backend_public_ips": [],
        "global_analytics_client_public_ip": None,
    }
    gac = dict(
        region,
        global_analytics_client_public_ip="198.51.100.9",
        global_analytics_client_private_ip="10.9.0.9",
    )
    outputs = {
        "project_tag": {"value": cell.project_tag},
        "regions": {"value": {"eu": gac, "us": region}},
    }
    inventory = cells.inventory_from_outputs(cell, outputs)
    assert inventory["all"]["vars"] == {"infra_inventory_cell": CELL_ID}
    children = inventory["all"]["children"]
    assert set(children["coordinators"]["hosts"]) == {"eu-coord-1", "us-coord-1"}
    assert set(children["workers"]["hosts"]) == {
        "eu-worker-1",
        "eu-worker-2",
        "us-worker-1",
        "us-worker-2",
    }
    assert set(children["analytics_clients"]["hosts"]) == {"eu-analytics-1"}
    # One shared VPC: no WireGuard roles.
    for group in children.values():
        assert all("wireguard_role" not in hostvars for hostvars in group["hosts"].values())

    outputs["project_tag"]["value"] = "master-regimes"
    with pytest.raises(CellError, match="do not belong"):
        cells.inventory_from_outputs(cell, outputs)


GEO_CELL_ID = "eu-us-wan-2c"


def edit_geo_config(root: Path, change) -> None:
    path = root / "configs" / "cells" / f"{GEO_CELL_ID}.yml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(config)
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def test_geo_cell_gives_each_vultr_region_its_own_network(root: Path) -> None:
    cell = Cell(GEO_CELL_ID, root)
    code, messages = cells.validate_cell(cell)
    assert code == 0, messages
    assert cells.geo_separated_regions(yaml.safe_load(cell.config.read_text())) == ["us"]

    cells.render_cell(cell)
    tfvars = json.loads(cell.tfvars.read_text(encoding="utf-8"))
    anchor, us = tfvars["anchor"], tfvars["members"]["us"]
    assert (anchor["region_code"], us["region_code"]) == ("ams", "ewr")
    assert (anchor["vpc_v4_subnet"], anchor["vpc_v4_subnet_mask"]) == ("10.61.0.0", 24)
    assert (us["vpc_v4_subnet"], us["vpc_v4_subnet_mask"]) == ("10.62.0.0", 24)
    assert anchor["worker_count"] == us["worker_count"] == 2
    assert anchor["global_analytics_client_region_code"] == "ams"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c["regions"]["us"].pop("vpc_v4_cidr"), "region us needs vpc_v4_cidr"),
        (
            lambda c: c["regions"]["us"].update(vpc_v4_cidr="10.61.0.128/25"),
            "overlaps eu",
        ),
        (lambda c: c["regions"]["us"].update(vpc_v4_cidr="45.32.0.0/24"), "must be private"),
        (lambda c: c["global_analytics"].update(vultr_region="ewr"), "GAC in anchor Vultr region"),
        (lambda c: c["global_analytics"].update(attach_vpc=False), "GAC in anchor Vultr region"),
    ],
)
def test_geo_cell_validation(root: Path, change, message: str) -> None:
    edit_geo_config(root, change)
    code, messages = cells.validate_cell(Cell(GEO_CELL_ID, root))
    assert code == 1
    assert any(message in line for line in messages if line.startswith("[FAIL]")), messages


def test_single_vpc_cell_rejects_a_member_network(root: Path) -> None:
    edit_config(root, lambda c: c["regions"]["us"].update(vpc_v4_cidr="10.62.0.0/24"))
    code, messages = cells.validate_cell(Cell(CELL_ID, root))
    assert code == 1
    assert any("shares the anchor VPC" in line for line in messages), messages


def test_geo_inventory_links_remote_nodes_to_the_gac(root: Path) -> None:
    cell = Cell(GEO_CELL_ID, root)

    def region(code: str, prefix: str, public: str) -> dict:
        return {
            "region": code,
            "vpc_cidr": f"{prefix}.0/24",
            "coordinator_public_ip": f"{public}.1",
            "coordinator_private_ip": f"{prefix}.3",
            "worker_public_ips": [f"{public}.2", f"{public}.3", f"{public}.4"],
            "worker_private_ips": [f"{prefix}.4", f"{prefix}.5", f"{prefix}.6"],
            "backend_public_ips": [],
            "global_analytics_client_public_ip": None,
        }

    eu = dict(
        region("ams", "10.61.0", "198.51.100"),
        global_analytics_client_public_ip="198.51.100.9",
        global_analytics_client_private_ip="10.61.0.9",
    )
    outputs = {
        "project_tag": {"value": cell.project_tag},
        "regions": {"value": {"eu": eu, "us": region("ewr", "10.62.0", "203.0.113")}},
    }
    inventory = cells.inventory_from_outputs(cell, outputs)
    hosts = {}
    for group in inventory["all"]["children"].values():
        hosts.update(group["hosts"])
    assert hosts["eu-analytics-1"]["wireguard_role"] == "hub"
    spokes = sorted(name for name, v in hosts.items() if v.get("wireguard_role") == "spoke")
    assert spokes == ["us-coord-1", "us-worker-1", "us-worker-2", "us-worker-3"]
    for name in spokes:
        assert hosts[name]["postgresql_private_allowed_cidrs_extra"] == ["10.61.0.9/32"]
        assert hosts[name]["citracer_agent_controller_cidr"] == "10.61.0.9/32"
    assert all("wireguard_role" not in hosts[name] for name in hosts if name.startswith("eu-w"))
    # Every occurrence of a host carries the same variables.
    for group in inventory["all"]["children"].values():
        for name, hostvars in group["hosts"].items():
            assert hostvars == hosts[name]


def test_cell_ids_are_restricted() -> None:
    for bad in ("", "x", "Upper", "../main", "a" * 40):
        with pytest.raises(CellError):
            Cell(bad)


def test_main_lifecycle_targets_refuse_a_cell() -> None:
    process = subprocess.run(
        ["make", "-s", "state-check", f"CELL={CELL_ID}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode != 0
    assert "does not accept CELL" in process.stderr


def test_run_ansible_refuses_cell_inputs_without_infra_cell() -> None:
    process = subprocess.run(
        [str(REPO_ROOT / "common-scripts" / "run_ansible.sh"), "ansible", "all", "--list-hosts"],
        env={"PATH": "/usr/bin:/bin", "ANSIBLE_INVENTORY": "/elsewhere/inventory.json"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 2
    assert "without INFRA_CELL" in process.stderr


def test_scale_down_allows_only_surplus_workers_and_their_wireguard_rules(root: Path) -> None:
    cell = Cell(CELL_ID, root)
    worker = change(
        'module.member["us"].vultr_instance.worker[2]',
        "vultr_instance",
        ["delete"],
        label="mrc-eu-us-gac-2c-us-worker-3",
        plan="vhf-2c-2gb",
    )
    rule = change(
        "module.anchor.vultr_firewall_rule.analytics_wireguard_from_peers[3]",
        "vultr_firewall_rule",
        ["delete"],
    )
    plan = {"resource_changes": [worker, rule]}
    with pytest.raises(CellError, match="would delete"):
        cells.check_plan(cell, plan)
    summary = cells.check_plan(cell, plan, scale_down=True)
    assert summary == {"actions": {"delete": 2}, "instances_by_plan": {"vhf-2c-2gb": 1}}

    refused = [
        change(
            "module.anchor.vultr_instance.coordinator[0]",
            "vultr_instance",
            ["delete"],
            label="mrc-eu-us-gac-2c-eu-coord",
        ),
        change(
            "module.anchor.vultr_instance.worker[1]",
            "vultr_instance",
            ["delete", "create"],
            label="mrc-eu-us-gac-2c-eu-worker-2",
        ),
        change(
            "module.anchor.vultr_instance.worker[1]",
            "vultr_instance",
            ["delete"],
            label="master-regimes-eu-worker-2",
        ),
    ]
    for bad in refused:
        with pytest.raises(CellError):
            cells.check_plan(cell, {"resource_changes": [bad]}, scale_down=True)
