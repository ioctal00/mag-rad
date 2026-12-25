from copy import deepcopy
import hashlib
import json

import pytest

from citracer.analysis.trace_ir import write_csv
from citracer.analysis.trace_ir_schema import TABLE_COLUMNS
from citracer.analysis.trace_view import TABLES, coordinator_role, export_view, project, ranked_task_groups, task_concentration


def fixture():
    tables = {name: [] for name in TABLES}
    def row(table, **values):
        result = dict.fromkeys(TABLE_COLUMNS[table])
        result.update(values)
        tables[table].append(result)
        return result
    row("gac", plan_id="gac-plan", owner_node_id="trace", output_rows=5,
        duration_ms=100, temp_written_blocks=0, temp_written_bytes=None)
    row("coordinators", coordinator_id="coord", plan_id="coord-plan", root_type="Custom Scan",
        task_plan_coverage="matched_observed_remote_tasks", worker_base_rows=100)
    row("paths", path_id="path-a", coordinator_id="coord", region="eu", attribution="attributed",
        coordinator_shared_by_paths=1, worker_base_rows=100, coordinator_output_rows=10,
        worker_to_output_ratio=10, worker_base_rows_scope="complete_direct_remote_tasks",
        fdw_bytes=0, fdw_emitted_rows=0, remote_sql="SELECT 1",
        fdw_bytes_measurement={"availability": "observed", "value": 0})
    return tables


def write_tir(path, tables):
    path.mkdir()
    for name in TABLES:
        write_csv(path / f"{name}.csv", tables[name], TABLE_COLUMNS[name])
    (path / "manifest.json").write_text(json.dumps({"sha256": {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()}}))


def test_projection_preserves_values_and_missing_bytes_without_new_formula():
    tables = fixture()
    original = deepcopy(tables)
    view = project(tables)
    assert tables == original
    assert view["gac"]["temp_written_bytes"] is None
    assert view["gac"]["temp_written_blocks"] == 0
    assert view["paths"][0]["fdw_bytes"] == 0
    assert view["paths"][0]["worker_to_output_ratio"] == 10
    assert view["fdw_total"]["value"] is None


def test_shared_command_is_referenced_not_copied():
    tables = fixture()
    second = {**tables["paths"][0], "path_id": "path-b"}
    tables["paths"].append(second)
    view = project(tables)
    assert {p["coordinator_label"] for p in view["paths"]} == {"C1"}
    for p in view["paths"]:
        assert p["view_status"] == "shared_coordinator"
        assert p["worker_base_rows"] is None and p["worker_to_output_ratio"] is None
    assert tables["coordinators"][0]["worker_base_rows"] == 100


@pytest.mark.parametrize("status", ["unresolved", "partial_scope"])
def test_missing_or_partial_assignment_does_not_claim_complete_work(status):
    tables = fixture()
    p = tables["paths"][0]
    if status == "unresolved":
        p["coordinator_id"] = None
        p["attribution"] = "unresolved"
    else:
        p["worker_base_rows_scope"] = "not_a_complete_direct_remote_task_scope"
    result = project(tables)["paths"][0]
    assert result["view_status"] == status
    assert result["worker_base_rows"] is None
    assert result["worker_to_output_ratio"] is None


@pytest.mark.parametrize("measurement", [None, {"availability": "estimated", "value": 0},
                                         {"availability": "observed", "value": 12}])
def test_fdw_value_requires_consistent_observed_wrapper(measurement):
    tables = fixture()
    tables["paths"][0]["fdw_bytes_measurement"] = measurement
    assert project(tables)["paths"][0]["fdw_bytes"] is None


def test_export_uses_only_tir_and_does_not_modify_source(tmp_path):
    source, output = tmp_path / "tir", tmp_path / "view"
    tables = fixture()
    tables["paths"].append({**tables["paths"][0], "path_id": "path-b"})
    task = dict.fromkeys(TABLE_COLUMNS["tasks"])
    task.update(task_id="t1", coordinator_id="coord", worker="worker-host")
    tables["tasks"].append(task)
    write_tir(source, tables)
    before = {p.name: p.read_bytes() for p in source.iterdir()}
    view = export_view(source, output)
    assert view["paths"][0]["view_status"] == "shared_coordinator"
    assert {p.name for p in output.glob("C*.md")} == {"C1.md"}
    assert "[C1](C1.md)" in (output / "README.md").read_text()
    assert "worker-host" in (output / "C1.md").read_text()
    assert before == {p.name: p.read_bytes() for p in source.iterdir()}
    with pytest.raises(ValueError, match="empty"):
        export_view(source, output)


def test_rejects_changed_tir_and_overlapping_output(tmp_path):
    source = tmp_path / "tir"
    write_tir(source, fixture())
    with pytest.raises(ValueError, match="separate"):
        export_view(source, source / "view")
    (source / "paths.csv").write_text("modified")
    with pytest.raises(ValueError, match="checksum"):
        export_view(source, tmp_path / "view")


def test_rejects_multiple_gac_and_duplicate_path_ids():
    tables = fixture()
    tables["gac"].append(tables["gac"][0])
    with pytest.raises(ValueError, match="one GAC"):
        project(tables)
    tables["gac"].pop()
    tables["paths"].append(tables["paths"][0])
    with pytest.raises(ValueError, match="Duplicate"):
        project(tables)


def add_workers(tables, values=(10, 90)):
    c = tables["coordinators"][0]
    c.update(root_operator_id="root", remote_task_count=32)
    for i, value in enumerate(values):
        row = dict.fromkeys(TABLE_COLUMNS["workers"])
        row.update(coordinator_id="coord", phase_id="coord-plan", worker=f"worker-{i}",
                   input_kind="base_relation", attribution="attributed", base_rows=value,
                   aggregation_status="observed_statements_only")
        tables["workers"].append(row)
    d = dict.fromkeys(TABLE_COLUMNS["distributions"])
    total = sum(v for v in values if v is not None)
    d.update(coordinator_id="coord", phase_id="coord-plan", input_kind="base_relation",
             metric="base_rows", n=len(values), known_n=sum(v is not None for v in values),
             total=total, max_share=max((v for v in values if v is not None), default=0) / total if total else None)
    tables["distributions"].append(d)


def test_first_table_exposes_real_share_without_claiming_pressure(tmp_path):
    tables = fixture()
    add_workers(tables)
    source, output = tmp_path / "tir", tmp_path / "view"
    write_tir(source, tables)
    view = export_view(source, output)
    s = view["paths"][0]["coordinator_summary"]
    assert s["observed_worker_count"] == 2
    assert s["max_worker_base_share"] == .9
    text = (output / "README.md").read_text()
    assert "32 / 2" in text and "90,0%" in text


@pytest.mark.parametrize("values,status,share", [((10,), "observed_population", 1),
    ((0, 0), "zero_total", None), ((None, 90), "partial_measurements", None)])
def test_single_worker_zero_and_incomplete_measurements(values, status, share):
    tables = fixture()
    add_workers(tables, values)
    s = project(tables)["paths"][0]["coordinator_summary"]
    assert s["distribution_status"] == status
    assert s["max_worker_base_share"] == share


@pytest.mark.parametrize("field,value", [("phase_id", "other-phase"),
    ("group_id", "group"), ("input_kind", "intermediate_result")])
def test_different_populations_never_collapsed_to_one_share(field, value):
    tables = fixture()
    add_workers(tables)
    tables["workers"][1][field] = value
    s = project(tables)["paths"][0]["coordinator_summary"]
    assert s["max_worker_base_share"] is None
    assert s["distribution_status"] == "multiple_or_non_direct_scopes"


def test_group_work_has_one_page_and_not_a_per_path_distribution(tmp_path):
    tables = fixture()
    add_workers(tables)
    for w in tables["workers"]:
        w.update(coordinator_id=None, group_id="group", attribution="group_scoped")
    tables["coordinators"].append({**tables["coordinators"][0], "coordinator_id": "coord2"})
    tables["paths"].append({**tables["paths"][0], "path_id": "path-b", "coordinator_id": "coord2"})
    b = dict.fromkeys(TABLE_COLUMNS["bindings"])
    b.update(group_id="group", evidence={"candidate_regional_execution_refs": ["coord", "coord2"]})
    tables["bindings"].append(b)
    source, output = tmp_path / "tir", tmp_path / "view"
    write_tir(source, tables)
    view = export_view(source, output)
    assert len(view["shared_work_groups"]) == 1
    assert all(p["coordinator_summary"]["max_worker_base_share"] is None for p in view["paths"])
    assert len(list(output.glob("G*.md"))) == 1
    assert "[G1](G1.md)" in (output / "README.md").read_text()


def test_plan_role_uses_ancestry_and_never_worker_operator_types():
    tables = fixture()
    c = tables["coordinators"][0]
    c["root_operator_id"] = "citus"
    tables["operators"] = [dict(operator_id="citus", plan_id="coord-plan", operator_type="Custom Scan",
                                properties={"Custom Plan Provider": "Citus Adaptive"}),
                           dict(operator_id="worker-aggregate", plan_id="worker-plan", operator_type="Aggregate", properties={})]
    assert coordinator_role(tables, c)["status"] == "citus_root"
    tables["operators"].append(dict(operator_id="aggregate", plan_id="coord-plan", operator_type="Aggregate", properties={}))
    c["root_operator_id"] = "aggregate"
    assert coordinator_role(tables, c)["status"] == "unknown"
    tables["relations"] = [dict(graph="operator_execution_graph", source="aggregate", target="citus", relation="plan_child")]
    role = coordinator_role(tables, c)
    assert role["status"] == "local_above_citus"
    assert role["label"] == "Aggregate iznad Citusa"
    assert set(role["operator_ids"]) == {"aggregate", "citus"}
    tables["operators"][0]["properties"]["Parent Relationship"] = "InitPlan"
    assert coordinator_role(tables, c)["status"] == "unknown"


def test_task_sort_is_scoped_descending_unknown_last_and_not_mutating():
    tasks = [{"task_id": key, "base_rows": value, "measurement_binding": "unique_worker_statement",
              "phase_id": "p", "input_kind": "base_relation"}
             for key, value in [("unknown", None), ("small", 0), ("tie-b", 100), ("tie-a", 100)]]
    tasks.append({**tasks[2], "task_id": "other", "phase_id": "other", "base_rows": 999})
    original = deepcopy(tasks)
    groups = dict(ranked_task_groups(tasks))
    assert [t["task_id"] for t in groups[("p", "base_relation")]] == ["tie-a", "tie-b", "small", "unknown"]
    assert [t["task_id"] for t in groups[("other", "base_relation")]] == ["other"]
    assert tasks == original


def task_population():
    tables = fixture()
    add_workers(tables, (10, 90))
    c = tables["coordinators"][0]
    c.update(remote_task_count=20, planned_task_count=20, worker_base_rows_scope="complete_direct_remote_tasks")
    for i in range(20):
        t = dict.fromkeys(TABLE_COLUMNS["tasks"])
        t.update(task_id=f"t{i}", coordinator_id="coord", phase_id="coord-plan",
                 execution_site="worker", input_kind="base_relation", base_rows=5,
                 measurement_binding="unique_worker_statement", observed_worker_execution_ids=[f"e{i}"])
        tables["tasks"].append(t)
    return tables, c


def test_task_share_distinct_from_worker_share():
    tables, c = task_population()
    s = project(tables)["paths"][0]["coordinator_summary"]
    assert s["max_worker_base_share"] == .9
    assert s["task_concentration"]["max_task_base_share"] == .05
    assert task_concentration(tables, c)["total_base_rows"] == 100


@pytest.mark.parametrize("problem", ["missing", "duplicate", "partial", "other_phase", "other_input", "wrong_total", "zero"])
def test_task_share_requires_complete_same_scope(problem):
    tables, c = task_population()
    task = tables["tasks"][0]
    if problem == "missing":
        task["base_rows"] = None
    elif problem == "duplicate":
        task["observed_worker_execution_ids"] = tables["tasks"][1]["observed_worker_execution_ids"]
    elif problem == "partial":
        c["worker_base_rows_scope"] = "not_a_complete_direct_remote_task_scope"
    elif problem == "other_phase":
        task["phase_id"] = "other"
    elif problem == "other_input":
        task["input_kind"] = "intermediate_result"
    elif problem == "wrong_total":
        c["worker_base_rows"] = 110
    elif problem == "zero":
        c["worker_base_rows"] = 0
        for t in tables["tasks"]:
            t["base_rows"] = 0
    assert task_concentration(tables, c)["max_task_base_share"] is None


def test_multiregion_shared_command_keeps_one_coordinator_page(tmp_path):
    tables = fixture()
    add_workers(tables)
    tables["paths"].append({**tables["paths"][0], "path_id": "eu-second"})
    tables["coordinators"].append({**tables["coordinators"][0], "coordinator_id": "us-command", "region": "us"})
    tables["paths"].append({**tables["paths"][0], "path_id": "us-path", "region": "us", "coordinator_id": "us-command"})
    source, output = tmp_path / "tir", tmp_path / "view"
    write_tir(source, tables)
    result = export_view(source, output)
    eu = [p for p in result["paths"] if p["region"] == "eu"]
    assert len(eu) == 2 and all(p["view_status"] == "shared_coordinator" for p in eu)
    assert all(p["worker_base_rows"] is None for p in eu)
    assert len({p["coordinator_label"] for p in eu}) == 1
    assert len(list(output.glob("C*.md"))) == 2
    assert len(tables["workers"]) == 2
