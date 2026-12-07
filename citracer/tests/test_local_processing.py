from copy import deepcopy

import pytest

from citracer.analysis.local_processing import build_local_processing_ledger, describe_operator
from citracer.comparison.account_diff import typed_values
from citracer.control.execution import normalize_session_settings, session_sql


def settings(**overrides):
    values = {"work_mem": "64", "hash_mem_multiplier": "2", "block_size": "8192",
              "track_io_timing": "on", "citracer.capture_buffers": "on", **overrides}
    return {k: {"value": v, "capture_scope": "target_backend"} for k, v in values.items()}


def op(**overrides):
    return {"Node Type": "Sort", "Actual Loops": 1, "Sort Space Type": "Disk",
            "Sort Space Used": 64, "Temp Written Blocks": 32, "Temp Read Blocks": 16,
            "Shared Read Blocks": 1, "Shared Hit Blocks": 3, **overrides}


def test_space_traffic_and_budget_are_distinct():
    result = describe_operator(op(), settings())
    assert result["measurements"]["Sort Space Used"]["value"] == 64
    assert result["ratios_and_conversions"]["temp_written_bytes"]["value"] == 262144
    assert result["ratios_and_conversions"]["sort_disk_to_memory_budget"]["value"] == 1
    assert result["ratios_and_conversions"]["shared_read_share"]["value"] == .25


def test_opt_in_io_settings_remain_transaction_local():
    profile = {"track_io_timing": "on", "citracer.capture_buffers": "on",
               "citracer.capture_timing": "off"}
    assert normalize_session_settings(profile) == profile
    sql = session_sql("SELECT 1", trace_id="local-io", timeout_seconds=60,
                            read_only=True, session_settings=profile)
    assert "BEGIN READ ONLY;" in sql
    for name, value in profile.items():
        assert f"SET LOCAL {name} = '{value}';" in sql


@pytest.mark.parametrize("timing,value,expected", [
    ("on", 0, None), ("off", 0, "track_io_timing_disabled"),
    ("on", None, "missing_or_invalid_measurement"),
])
def test_zero_disabled_missing(timing, value, expected):
    p = op(**{"Shared I/O Read Time": value})
    result = describe_operator(p, settings(track_io_timing=timing))
    measure = result["measurements"]["Shared I/O Read Time"]
    assert measure["reason_code"] == expected
    assert measure["value"] == (0 if expected is None else None)


def test_no_alias_from_legacy_io_to_pg18_shared():
    result = describe_operator(op(**{"I/O Read Time": 5}), settings())
    assert result["measurements"]["I/O Read Time"]["value"] == 5
    assert result["measurements"]["Shared I/O Read Time"]["value"] is None


def test_memoize_uses_hash_budget_not_work_mem_alone():
    p = op(**{"Node Type": "Memoize", "Peak Memory Usage": 128,
              "Cache Hits": 3, "Cache Misses": 1, "Cache Evictions": 1})
    result = describe_operator(p, settings())
    assert result["ratios_and_conversions"]["peak_memory_to_hash_budget"]["value"] == 1
    assert result["ratios_and_conversions"]["memoize_miss_share"]["value"] == .25


def test_no_budget_from_ambient_or_missing_settings():
    for s in ({}, {"work_mem": {"value": "64", "capture_scope": "node_snapshot"}}):
        assert describe_operator(op(), s)["ratios_and_conversions"][
            "sort_disk_to_memory_budget"]["value"] is None


@pytest.mark.parametrize("loops", [None, 0])
def test_unexecuted_or_unknown_not_zero(loops):
    result = describe_operator(op(**{"Actual Loops": loops, "Temp Written Blocks": 0}), settings())
    assert result["measurements"]["Temp Written Blocks"]["value"] is None


def test_parallel_budget_is_not_assumed_per_operator():
    result = describe_operator(op(), settings(), parallel_scope=True)
    assert result["ratios_and_conversions"]["sort_disk_to_memory_budget"]["value"] is None
    assert result["measurements"]["Sort Space Used"]["value"] == 64


def test_hash_growth_not_repeated_build_comparison():
    p = op(**{"Node Type": "Hash", "Hash Batches": 16, "Original Hash Batches": 4})
    assert describe_operator(p, settings())["ratios_and_conversions"]["hash_batch_growth"]["value"] == 4
    p["Actual Loops"] = 2
    assert describe_operator(p, settings())["ratios_and_conversions"]["hash_batch_growth"]["value"] is None


def test_no_global_block_size_fallback():
    assert describe_operator(op(), {})["ratios_and_conversions"]["temp_written_bytes"]["value"] is None
    result = describe_operator(op(), settings(block_size="4096"))
    assert result["ratios_and_conversions"]["temp_written_bytes"]["value"] == 131072


@pytest.mark.parametrize("action", ["Read", "Written"])
def test_measured_zero_blocks_needs_no_block_size(action):
    p = op(**{f"Temp {action} Blocks": 0})
    m = describe_operator(p, {})["ratios_and_conversions"][f"temp_{action.lower()}_bytes"]
    assert m["value"] == 0
    assert m["availability"] == "observed"
    assert m["sources"] == [f"properties.Temp {action} Blocks"]


@pytest.mark.parametrize("mode", ["disabled", "unexecuted", "unknown_execution", "ambiguous", "missing"])
def test_zero_byte_conversion_does_not_bypass_measurement_guards(mode):
    p = op(**{"Temp Written Blocks": None if mode == "missing" else 0})
    s = settings(**{"citracer.capture_buffers": "off"}) if mode == "disabled" else {}
    if mode in {"unexecuted", "unknown_execution"}:
        p["Actual Loops"] = 0 if mode == "unexecuted" else None
    m = describe_operator(p, s, invalid_scope=mode == "ambiguous")["ratios_and_conversions"]["temp_written_bytes"]
    assert m["value"] is None and m["availability"] == "unavailable"


def test_no_inclusive_sum_and_statement_settings_stay_separate():
    nodes, plans, identities = [], [], []
    for sequence, memory in ((1, "64"), (2, "128")):
        owner = f"statement-{sequence}"
        nodes.append({"id": owner, "attributes": {
            "worker_pid": 101, "backend_statement_sequence": sequence,
            "effective_settings": settings(work_mem=memory)}})
        plans.append({"plan_id": owner, "owner_node_id": owner, "owner_relation": "worker_plan"})
        for position in ("root", "child"):
            ident = f"{owner}-{position}"
            nodes.append({"id": ident, "attributes": {"properties": op()}})
            identities.append({"operator_id": ident, "plan_id": owner,
                               "root_operator_id": f"{owner}-root"})
    document = {"operator_execution_graph": {"nodes": nodes},
                "canonical_trace": {"plan_scope_index": {
                    "plans": plans, "operator_identities": identities}}}
    original = deepcopy(document)
    ledger = build_local_processing_ledger(document)
    records = ledger["records"]
    assert [r["ratios_and_conversions"]["sort_disk_to_memory_budget"]["value"]
            for r in records] == [1, 1, .5, .5]
    assert "total" not in ledger
    assert typed_values(ledger) == {}  # No accidental cross-run positional alignment.
    assert document == original


def test_invalid_scope_retains_unknown_not_false_zero():
    result = describe_operator(op(), settings(), invalid_scope=True)
    assert result["measurements"]["Temp Written Blocks"]["reason_code"] == "ambiguous_plan_scope"


def test_serial_sort_above_gather_and_unrelated_scope_error():
    nodes = [{"id": "owner", "attributes": {"effective_settings": settings()}}]
    identities = []
    for ident, kind in (("root", "Sort"), ("gather", "Gather"), ("below", "Sort")):
        nodes.append({"id": ident, "attributes": {"properties": op(**{"Node Type": kind})}})
        identities.append({"operator_id": ident, "plan_id": "p", "root_operator_id": "root"})
    document = {"operator_execution_graph": {"nodes": nodes, "edges": [
        {"relation": "plan_child", "source": "root", "target": "gather"},
        {"relation": "plan_child", "source": "gather", "target": "below"},
    ]}, "canonical_trace": {"plan_scope_index": {
        "plans": [{"plan_id": "p", "owner_node_id": "owner"}],
        "operator_identities": identities,
        "issues": [{"code": "unscoped_plan_child", "source": "other", "target": "missing"}],
    }}}
    rows = build_local_processing_ledger(document)["records"]
    assert rows[0]["ratios_and_conversions"]["sort_disk_to_memory_budget"]["value"] == 1
    assert rows[2]["ratios_and_conversions"]["sort_disk_to_memory_budget"]["value"] is None
    assert all(r["measurements"]["Temp Written Blocks"]["value"] == 32 for r in rows)
    document["canonical_trace"]["plan_scope_index"]["issues"].append({
        "code": "operator_assigned_to_multiple_plan_scopes", "plan_ids": ["p", "other"]})
    rows = build_local_processing_ledger(document)["records"]
    assert all(r["measurements"]["Temp Written Blocks"]["value"] is None for r in rows)


@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf")])
def test_invalid_values(bad):
    result = describe_operator(op(**{"Shared Read Blocks": bad}), settings())
    assert result["ratios_and_conversions"]["shared_read_share"]["value"] is None
