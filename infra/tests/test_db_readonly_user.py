from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ROLE_TASKS = REPO_ROOT / "ansible" / "roles" / "db_readonly_user" / "tasks" / "main.yml"
VERIFY_CITUS = REPO_ROOT / "ansible" / "playbooks" / "verify-citus.yml"


def test_analytics_readonly_role_maps_existing_postgres_fdw_servers() -> None:
    tasks = ROLE_TASKS.read_text(encoding="utf-8")

    assert "wrapper.fdwname = 'postgres_fdw'" in tasks
    assert "DROP USER MAPPING IF EXISTS FOR %I SERVER %I" in tasks
    assert "CREATE USER MAPPING FOR %I SERVER %I" in tasks
    assert "password_required %L" in tasks
    assert "GRANT USAGE ON FOREIGN SERVER %I TO %I" in tasks
    assert "when: \"'analytics_clients' in group_names\"" in tasks
    assert "no_log: true" in tasks


def test_readonly_role_supports_citus_internal_worker_connections() -> None:
    tasks = ROLE_TASKS.read_text(encoding="utf-8")

    assert "pg_catalog.pg_dist_authinfo" in tasks
    assert "ON CONFLICT (nodeid, rolename)" in tasks
    assert "format('password=%L'" in tasks
    assert "when: \"'coordinators' in group_names\"" in tasks


def test_citus_verification_requires_readonly_internal_auth_records() -> None:
    playbook = VERIFY_CITUS.read_text(encoding="utf-8")

    assert "pg_catalog.pg_dist_authinfo" in playbook
    assert "nodeid IN (-1, 0)" in playbook
    assert "citus_verify_readonly_auth_count.stdout | trim | int == 2" in playbook
