from copy import deepcopy
import json

import pytest

from citracer.analysis.trace_ir import (
    build_tir, distribution, empirical_percentiles, export_trace, ratio, rows, strict_sum,
)
from citracer.analysis.trace_ir_schema import (
    FIELDS, TABLE_COLUMNS, TABLE_MEANINGS, dictionary, validate_tables, write_dictionary,
)
from citracer.core.model import TraceContractError


def fixture():
    nodes, edges, plans, identities = [], [], [], []
    def node(id, kind, **attrs):
        nodes.append({"id": id, "kind": kind, "attributes": attrs})
    def edge(src, rel, dst):
        edges.append({"id": f"e{len(edges)}", "source": src, "relation": rel,
                      "target": dst, "attributes": {}})
    def plan(owner, relation, root, props):
        pid = "plan-" + root
        node(root, "worker_operator" if owner.startswith("w") else "regional_operator",
             properties=props)
        edge(owner, relation, root)
        plans.append(dict(plan_id=pid, owner_node_id=owner, statement_id=owner,
                          owner_relation=relation, root_operator_id=root, backend_id=owner))
        identities.append(dict(plan_id=pid, statement_id=owner, root_operator_id=root,
                               operator_id=root, backend_id=owner))
    base = {"Node Type": "Seq Scan", "Actual Rows": 10, "Actual Loops": 2,
            "Temp Written Blocks": 0, "Temp Read Blocks": 0,
            "Shared Read Blocks": 2, "Shared Hit Blocks": 8}
    node("trace", "trace")
    plan("trace", "gac_plan", "gac", {**base, "Node Type": "Foreign Scan"})
    node("coord", "regional_execution", region="eu", planned_task_count=2)
    plan("coord", "regional_plan", "coord-root", {**base, "Node Type": "Custom Scan"})
    for i, amount in enumerate([7, 3]):
        node(f"t{i}", "citus_task", execution_site="worker", worker_endpoint=f"host{i}", region="eu")
        edge("coord-root", "citus_task", f"t{i}")
        node(f"w{i}", "worker_execution", worker_endpoint=f"host{i}", region="eu", duration_ms=2)
        edge(f"t{i}", "actual_worker_execution", f"w{i}")
        plan(f"w{i}", "actual_worker_plan", f"root{i}", {**base, "Actual Rows": amount})
    return {"operator_execution_graph": {"nodes": nodes, "edges": edges},
            "canonical_trace": {"plan_scope_index": {"plans": plans, "operator_identities": identities}}}


def test_rows_missing_loops_not_assumed_one():
    assert rows({"Actual Rows": 5}) is None
    assert rows({"Actual Rows": 5, "Actual Loops": 2}) == 10
    assert rows({"Actual Rows": -1, "Actual Loops": 2}) is None
    assert rows({"Actual Rows": -1, "Actual Loops": -2}) is None
    assert rows({"Actual Rows": True, "Actual Loops": 2}) is None


def test_transfer_vocabulary_names_coordinator_and_preserves_provenance(monkeypatch):
    record = {'boundary_record_id': 'boundary:1', 'boundary_kind': 'worker_to_region',
              'region': 'eu', 'source': {'role': 'worker'},
              'target': {'role': 'regional_coordinator'}}
    before = deepcopy(record)
    monkeypatch.setattr('citracer.analysis.trace_ir.build_typed_boundary_ledger',
                        lambda _: {'records': [record]})
    row = build_tir(fixture())['transfers'][0]
    assert row['kind'] == 'worker_to_coordinator'
    assert row['target']['role'] == 'coordinator'
    assert row['region'] == 'eu'
    assert row['provenance'] == record == before


def test_distributions_scale_invariance_and_single_worker():
    assert distribution([7, 3])["isf"] == pytest.approx(.4)
    assert distribution([70, 30])["isf"] == pytest.approx(.4)
    assert distribution([10])["isf"] is None
    assert distribution([10])["reason"] == "single_observed_member"
    assert distribution([0, 0])["max_share"] is None
    assert distribution([7, None])["total"] is None
    assert ratio(1, 0) is None
    assert strict_sum([]) is None


@pytest.mark.parametrize("n,expected", [(1, (1, 1, 1)), (2, (1, 2, 2)),
                                     (32, (16, 31, 32)), (100, (50, 95, 99))])
def test_percentile_nearest_rank(n, expected):
    stats = empirical_percentiles(reversed(range(1, n + 1)))
    assert tuple(stats[k] for k in ("p50", "p95", "p99")) == expected
    assert stats["known_n"] == stats["n"] == n
    assert stats["coverage"] == "complete_observed_population"


def test_percentile_missing_is_not_zero_and_known_zero_is_retained():
    stats = empirical_percentiles([0, 10, None, float("nan"), float("inf"), -1, True])
    assert (stats["n"], stats["known_n"], stats["missing_n"]) == (7, 2, 5)
    assert stats["p50"] == stats["minimum"] == 0
    assert stats["p99"] == 10
    assert stats["coverage"] == "partial_observed_population"
    for values in ([], [None], [False, -1]):
        stats = empirical_percentiles(values)
        assert stats["p95"] is None and stats["coverage"] == "unavailable"


def test_task_and_statement_percentile_populations_are_separate():
    t = build_tir(fixture())
    ps = [r for r in t["percentiles"] if r["metric"] == "base_rows"]
    assert {p["population"] for p in ps} == {"observed_tasks", "observed_worker_statements"}
    assert all(p["known_n"] == 2 and p["p50"] == 6 and p["p95"] == 14 for p in ps)
    for p in t["percentiles"]:
        if p["unit"] == "ms":
            assert p["p95"] is None  # fixture has duration, but no source semantics


def test_timing_sources_never_pooled():
    d = fixture()
    for n in d["operator_execution_graph"]["nodes"]:
        if n["kind"] == "worker_execution":
            n["attributes"]["timing_source"] = "source-" + n["id"]
    ps = [p for p in build_tir(d)["percentiles"] if p["unit"] == "ms"]
    assert len(ps) == 4
    assert all(p["n"] == 1 and p["p95"] == 2 for p in ps)
    assert {p["timing_source"] for p in ps} == {"source-w0", "source-w1"}


def test_input_kinds_are_separate_percentile_groups():
    d = fixture()
    props = next(n for n in d["operator_execution_graph"]["nodes"] if n["id"] == "root1")["attributes"]["properties"]
    props.update({"Node Type": "Function Scan", "Function Name": "read_intermediate_result"})
    qs = [q for q in build_tir(d)["percentiles"] if q["metric"] == "base_rows"]
    assert len(qs) == 4
    assert {q["input_kind"] for q in qs} == {"base_relation", "intermediate_result"}
    assert all(q["n"] == 1 for q in qs)


def test_interval_and_setting_schema_with_actual_fields():
    d = fixture()
    attrs = next(n for n in d["operator_execution_graph"]["nodes"] if n["id"] == "w0")["attributes"]
    attrs["effective_settings"] = {"work_mem": {"value": 64, "unit": "kB"}}
    attrs["executor_timing"] = {"clock": "clock_monotonic", "complete": True,
        "source": "postgres_executor_segments", "clock_boot_id": "boot", "clock_namespace": "time:1",
        "segments": [{"call_index": 1, "kind": "run", "started_at_unix": 2000,
            "finished_at_unix": 2001, "start_monotonic_ns": 2**54 + 1,
            "end_monotonic_ns": 2**54 + 1000000001, "start_boundary_uncertainty_ms": 0.01,
            "end_boundary_uncertainty_ms": 0.01, "status": "completed"}]}
    t = build_tir(d)
    assert t["intervals"][0]["start_monotonic_ns"] == 2**54 + 1
    assert t["settings"][0]["name"] == "work_mem"


def test_many_tasks_cannot_claim_one_statement_for_percentiles():
    d = fixture()
    edges = d["operator_execution_graph"]["edges"]
    edge = next(e for e in edges if e["source"] == "t1" and e["relation"] == "actual_worker_execution")
    edge["target"] = "w0"
    t = build_tir(d)
    assert all(r["measurement_binding"] == "not_uniquely_measured" for r in t["tasks"])
    assert all(p["known_n"] == 0 for p in t["percentiles"] if p["population"] == "observed_tasks")


def test_unresolved_statements_not_pooled_for_quantiles():
    d = fixture()
    d["operator_execution_graph"]["edges"] = [
        e for e in d["operator_execution_graph"]["edges"] if e["relation"] != "actual_worker_execution"]
    t = build_tir(d)
    assert not [p for p in t["percentiles"] if p["population"] == "observed_worker_statements"]
    assert len([s for s in t["statements"] if s["layer"] == "worker"]) == 2


def test_dictionary_covers_every_table_and_column():
    assert set(TABLE_COLUMNS) == set(TABLE_MEANINGS)
    assert set(TABLE_COLUMNS) == set(dictionary()["tables"])
    for fields in TABLE_COLUMNS.values():
        assert len(fields) == len(set(fields))
        assert all(f in FIELDS and FIELDS[f][1] for f in fields)


def test_reject_undocumented_column_and_invalid_enum():
    t = build_tir(fixture())
    t["tasks"][0]["surprise"] = 1
    with pytest.raises(TraceContractError, match="undocumented"):
        validate_tables(t)
    t["tasks"][0].pop("surprise")
    t["tasks"][0]["input_kind"] = "probably_rows"
    with pytest.raises(TraceContractError, match="invalid TIR enum"):
        validate_tables(t)


def test_export_has_fixed_empty_headers_and_dictionary(tmp_path):
    import csv

    source = tmp_path / "trace.json"
    source.write_text(json.dumps(fixture()))
    out = tmp_path / "out"
    export_trace(source, out)
    for table, columns in TABLE_COLUMNS.items():
        with (out / f"{table}.csv").open() as f:
            assert next(csv.reader(f)) == columns
    assert json.loads((out / "schema.json").read_text()) == dictionary()
    assert "COLUMN-DICTIONARY.md" in json.loads((out / "manifest.json").read_text())["sha256"]
    write_dictionary(tmp_path / "docs")
    assert (out / "COLUMN-DICTIONARY.md").read_bytes() == (tmp_path / "docs/COLUMN-DICTIONARY.md").read_bytes()


def test_task_binding_root_only_and_shares():
    d = fixture()
    parent = next(n for n in d["operator_execution_graph"]["nodes"] if n["id"] == "root0")
    parent["attributes"]["properties"]["Temp Written Blocks"] = 5
    t = build_tir(d)
    assert [w["base_rows"] for w in t["workers"]] == [14, 6]
    assert [w["base_rows_share"] for w in t["workers"]] == [.7, .3]
    assert t["workers"][0]["temp_written_share"] == 1
    assert t["workers"][1]["temp_written_share"] == 0
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w0")["temp_written_bytes"] is None
    assert all(s["temp_written_bytes"] == 0 for s in t["statements"] if s["owner_node_id"] != "w0")


def test_zero_and_unknown_temp_are_distinct():
    d = fixture()
    next(n for n in d["operator_execution_graph"]["nodes"] if n["id"] == "root0")["attributes"]["properties"].pop("Temp Written Blocks")
    t = build_tir(d)
    assert t["workers"][0]["temp_written_blocks"] is None
    assert t["workers"][1]["temp_written_blocks"] == 0
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w0")["temp_written_bytes"] is None
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w1")["temp_written_bytes"] == 0
    assert all(w["temp_written_share"] is None for w in t["workers"])


def test_duplicate_task_links_do_not_duplicate_execution_work():
    d = fixture()
    d["operator_execution_graph"]["edges"].append({"id": "extra", "source": "t1",
        "target": "w0", "relation": "actual_worker_execution", "attributes": {}})
    t = build_tir(d)
    assert sum(w["base_rows"] for w in t["workers"]) == 20
    assert len(t["bindings"]) == 3


def test_group_scoped_never_copied_to_candidate_coordinators():
    d = fixture()
    g = d["operator_execution_graph"]
    g["nodes"].append({"id": "group", "kind": "regional_execution_group", "attributes": {}})
    g["edges"] = [e for e in g["edges"] if e["relation"] != "actual_worker_execution"]
    for i in range(2):
        g["edges"].append({"id": f"group{i}", "source": "group", "target": f"w{i}",
            "relation": "group_scoped_worker_execution", "attributes": {"candidate_regional_execution_refs": ["coord", "other"]}})
    t = build_tir(d)
    assert all(w["coordinator_id"] is None and w["group_id"] == "group" for w in t["workers"])
    assert sum(w["base_rows"] for w in t["workers"]) == 20


def test_unmatched_work_is_retained():
    d = fixture()
    d["operator_execution_graph"]["edges"] = [e for e in d["operator_execution_graph"]["edges"] if e["relation"] != "actual_worker_execution"]
    t = build_tir(d)
    assert len(t["workers"]) == 2
    assert all(w["attribution"] == "unresolved" for w in t["workers"])
    assert not t["distributions"]


def test_reject_cross_scope_plan_edge():
    d = fixture()
    d["operator_execution_graph"]["edges"].append({"id": "bad", "source": "root0", "target": "root1", "relation": "plan_child"})
    with pytest.raises(TraceContractError, match="crosses plan scope"):
        build_tir(d)


def test_reject_empty_trace():
    with pytest.raises(TraceContractError):
        build_tir({})


def test_intermediate_read_is_not_base_work():
    d = fixture()
    node = next(n for n in d["operator_execution_graph"]["nodes"] if n["id"] == "root0")
    node["attributes"]["properties"].update({"Node Type": "Function Scan", "Function Name": "read_intermediate_results"})
    t = build_tir(d)
    s = next(s for s in t["statements"] if s["owner_node_id"] == "w0")
    assert s["base_rows"] == 0
    assert s["base_rows_status"] == "structurally_absent"
    assert s["intermediate_read_rows"] == 14
    assert s["input_kind"] == "intermediate_result"


def test_child_temp_not_added_to_parent():
    d = fixture()
    g = d["operator_execution_graph"]
    parent = next(n for n in g["nodes"] if n["id"] == "root0")
    child = deepcopy(parent)
    child["id"] = "child"
    parent["attributes"]["properties"].update({"Node Type": "Sort", "Temp Written Blocks": 5})
    child["attributes"]["properties"]["Temp Written Blocks"] = 5
    g["nodes"].append(child)
    g["edges"].append({"id": "child-edge", "source": "root0", "target": "child", "relation": "plan_child"})
    ident = deepcopy(next(i for i in d["canonical_trace"]["plan_scope_index"]["operator_identities"] if i["operator_id"] == "root0"))
    ident["operator_id"] = "child"
    d["canonical_trace"]["plan_scope_index"]["operator_identities"].append(ident)
    t = build_tir(d)
    assert t["workers"][0]["temp_written_blocks"] == 5
    assert t["workers"][0]["base_rows"] == 14


def test_export_is_reproducible_and_source_unchanged(tmp_path):
    trace = tmp_path / "source.json"
    trace.write_text(json.dumps(fixture()))
    before = trace.read_bytes()
    dest = tmp_path / "tir"
    export_trace(trace, dest)
    first = {p.name: p.read_bytes() for p in dest.iterdir()}
    export_trace(trace, dest)
    assert first == {p.name: p.read_bytes() for p in dest.iterdir()}
    assert trace.read_bytes() == before


def test_conflicting_coordinator_binding_does_not_fill_path_work():
    d = fixture()
    g = d["operator_execution_graph"]
    # Another coordinator references an already bound execution.
    g["nodes"] += [{"id": "coord2", "kind": "regional_execution", "attributes": {"planned_task_count": 1}},
                   {"id": "c2-root", "kind": "regional_operator", "attributes": {"properties": {"Node Type": "Custom Scan", "Actual Rows": 1, "Actual Loops": 1}}},
                   {"id": "t2", "kind": "citus_task", "attributes": {"execution_site": "worker"}}]
    g["edges"] += [{"id": "c2-plan", "source": "coord2", "target": "c2-root", "relation": "regional_plan"},
                   {"id": "c2-task", "source": "c2-root", "target": "t2", "relation": "citus_task"},
                   {"id": "c2-bind", "source": "t2", "target": "w0", "relation": "actual_worker_execution"}]
    scope = d["canonical_trace"]["plan_scope_index"]
    scope["plans"].append(dict(plan_id="c2", owner_node_id="coord2", statement_id="coord2",
                              root_operator_id="c2-root", owner_relation="regional_plan", backend_id="c2"))
    scope["operator_identities"].append(dict(plan_id="c2", statement_id="coord2", root_operator_id="c2-root",
                                            operator_id="c2-root", backend_id="c2"))
    t = build_tir(d)
    assert all(c["worker_base_rows"] is None for c in t["coordinators"])
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w0")["attribution"] == "unresolved"


@pytest.mark.parametrize("n", [2, 3, 6, 16])
def test_dynamic_population_size(n):
    assert distribution([10] * n)["isf"] == pytest.approx(0)
    assert distribution([10] + [0] * (n - 1))["isf"] == pytest.approx(1)


def test_nested_statements_not_added_as_disjoint_work():
    d = fixture()
    for n in d["operator_execution_graph"]["nodes"]:
        if n["id"] in {"w0", "w1"}:
            n["attributes"].update(worker_endpoint="same-host", backend_lineage_id="backend")
            n["attributes"]["backend_statement_sequence"] = 1 if n["id"] == "w0" else 2
            n["attributes"]["parent_backend_statement_sequence"] = None if n["id"] == "w0" else 1
    t = build_tir(d)
    assert len(t["workers"]) == 1
    assert t["workers"][0]["base_rows"] is None
    assert t["workers"][0]["temp_written_blocks"] is None


def test_bytes_use_only_own_backend_setting():
    d = fixture()
    for n in d["operator_execution_graph"]["nodes"]:
        if n["id"] == "w0":
            n["attributes"]["effective_settings"] = {"block_size": {"value": "4096", "capture_scope": "target_backend"}}
        if n["id"] in {"root0", "root1"}:
            n["attributes"]["properties"]["Temp Written Blocks"] = 3
    t = build_tir(d)
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w0")["temp_written_bytes"] == 12288
    assert next(s for s in t["statements"] if s["owner_node_id"] == "w1")["temp_written_bytes"] is None
