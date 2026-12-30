from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_executor_segments_and_io_timing_default_on_with_node_override() -> None:
    import yaml

    role = REPO_ROOT / "ansible/roles/citracer_pg"
    defaults = yaml.safe_load((role / "defaults/main.yml").read_text(encoding="utf-8"))
    template = (role / "templates/citracer-pg.conf.j2").read_text(encoding="utf-8")
    assert defaults["citracer_pg_capture_executor_segments"] is True
    assert defaults["citracer_pg_track_io_timing"] is True
    assert (
        "citracer.capture_executor_segments = {{ 'on' if "
        "citracer_pg_capture_executor_segments | bool else 'off' }}"
    ) in template
    assert "track_io_timing = {{ 'on' if citracer_pg_track_io_timing | bool else 'off' }}" in template
    tasks = (role / "tasks/main.yml").read_text(encoding="utf-8")
    assert "current_setting('citracer.capture_executor_segments')" in tasks
    assert "current_setting('track_io_timing')" in tasks


def test_citracer_pg_skips_redundant_citus_control_wrappers_by_default() -> None:
    defaults = (
        REPO_ROOT / "ansible/roles/citracer_pg/defaults/main.yml"
    ).read_text(encoding="utf-8")

    assert "citracer_pg_capture_citus_control: false" in defaults


def test_citracer_pg_reads_its_fixed_setting_allowlist_without_role_filtering() -> None:
    source = (
        REPO_ROOT.parent / "citracer/extensions/citracer_pg/src/event.c"
    ).read_text(encoding="utf-8")

    assert re.search(
        r"GetConfigOption\(\s*setting_names\[index\],\s*true,\s*false\s*\)",
        source,
    )
    assert "GetConfigOptionByName" not in source


def test_hook_spool_allows_the_postgres_group_to_consume_batches() -> None:
    tasks = (
        REPO_ROOT / "ansible/roles/citracer_pg/tasks/main.yml"
    ).read_text(encoding="utf-8")

    assert 'mode: "2770"' in tasks


def test_database_changes_are_explicit_opt_in() -> None:
    defaults = (
        REPO_ROOT / "ansible/roles/citracer_agent/defaults/main.yml"
    ).read_text(encoding="utf-8")
    playbook = (REPO_ROOT / "ansible/playbooks/deploy-citracer-agent.yml").read_text(
        encoding="utf-8"
    )

    assert "citracer_agent_allow_broad_capture_windows: false" in defaults
    assert "citracer_agent_provision_trace_role" not in defaults
    assert "CITRACER_AGENT_PROVISION_TRACE_ROLE" not in playbook
    assert "CITRACER_AGENT_ENABLE_PLAN_LOGGING" not in playbook
    assert "CITRACER_AGENT_ALLOW_BROAD_CAPTURE_WINDOWS" in playbook
    assert "CITRACER_AGENT_MAX_BROAD_CAPTURE_SECONDS" in playbook

    template = (
        REPO_ROOT / "ansible/roles/citracer_agent/templates/agent.json.j2"
    ).read_text(encoding="utf-8")
    assert '"allow_broad_capture_windows"' in template
    assert '"max_broad_capture_seconds"' in template


def test_agent_and_controller_use_the_postgres_admin_identity() -> None:
    tasks = (REPO_ROOT / "ansible/roles/citracer_agent/tasks/main.yml").read_text(
        encoding="utf-8"
    )
    defaults = (
        REPO_ROOT / "ansible/roles/citracer_agent/defaults/main.yml"
    ).read_text(encoding="utf-8")
    controller_defaults = (
        REPO_ROOT / "ansible/roles/citracer_controller/defaults/main.yml"
    ).read_text(encoding="utf-8")
    agent_template = (
        REPO_ROOT / "ansible/roles/citracer_agent/templates/agent.json.j2"
    ).read_text(encoding="utf-8")
    agent_env = (
        REPO_ROOT / "ansible/roles/citracer_agent/templates/agent.env.j2"
    ).read_text(encoding="utf-8")

    assert "citracer_agent_database_role: postgres" in defaults
    assert "MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD" in defaults
    assert "citracer_controller_database_role: postgres" in controller_defaults
    assert "MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD" in controller_defaults
    assert '"127.0.0.1"' in agent_template
    assert "PGPASSWORD=" in agent_env
    assert "citracer_agent_trace_role" not in defaults
    assert "CREATE ROLE" not in tasks


def test_agent_network_and_process_boundaries_are_declared() -> None:
    tasks = (REPO_ROOT / "ansible/roles/citracer_agent/tasks/main.yml").read_text(
        encoding="utf-8"
    )
    service = (
        REPO_ROOT
        / "ansible/roles/citracer_agent/templates/citracer-agent.service.j2"
    ).read_text(encoding="utf-8")

    assert "citracer_agent_controller_cidr" in tasks
    assert "NoNewPrivileges=true" in service
    assert "ProtectSystem=strict" in service
    assert "ReadWritePaths={{ citracer_agent_spool_dir }}" in service
    assert "citracer_agent_hook_spool_dir" in service
    assert "citracer_agent_enable_hook_collector | bool" in service
