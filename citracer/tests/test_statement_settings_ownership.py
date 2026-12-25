from copy import deepcopy
import json

import pytest

from citracer.agent.assemble import assemble_trace_bundle
from citracer.core.evidence import OutputPolicy
from citracer.reconstruction.canonical_trace import build_plan_scope_index
from citracer.reconstruction.logical import build_logical_graph
from citracer.trace.document import build_trace_document, prepare_trace_document
from tests.fixtures import trace_bundle
from tests.test_agent import plan_document, write_distributed_capture


def settings(work_mem, multiplier):
    return {
        "work_mem": {"value": work_mem, "capture_scope": "target_backend"},
        "hash_mem_multiplier": {
            "value": multiplier,
            "capture_scope": "target_backend",
        },
    }


def bundle_with_statement_settings():
    bundle = trace_bundle()
    bundle["coordinator_task_plans"] = [{
        "region": "eu",
        "global_pid": "1001",
        "coordinator_pid": "5002",
        "coordinator_host": "eu-coord",
        "backend_lineage_id": "eu-coord:5002:start",
        "backend_statement_sequence": 1,
        "plan": {"Plan": {"Node Type": "Result", "Actual Rows": 1}},
    }]
    sources = {
        "gac_plan": bundle,
        "regional_plan": bundle["regional_plans"][0],
        "actual_worker_plan": bundle["worker_actual_plans"][0],
        "coordinator_task_plan": bundle["coordinator_task_plans"][0],
    }
    for index, source in enumerate(sources.values(), start=1):
        source["settings_snapshot_id"] = str(index) * 64
        source["effective_settings"] = settings(f"{index * 16}MB", str(index))
        source["backend_statement_sequence"] = 1
    return bundle, sources


def plan_owners(graph):
    nodes = {node["id"]: node for node in graph["nodes"]}
    scope = build_plan_scope_index(graph)
    return [
        (plan, nodes[plan["owner_node_id"]]["attributes"])
        for plan in scope["plans"]
    ]


def test_exact_owner_settings_survive_compact_full_and_replay():
    bundle, sources = bundle_with_statement_settings()
    documents = [
        build_trace_document(bundle, output_policy=OutputPolicy(detail_level=level))
        for level in ("compact", "full")
    ]
    assert documents[0]["document_id"] == documents[1]["document_id"]
    for document in [*documents, prepare_trace_document(documents[0])]:
        graph = document["operator_execution_graph"]
        for plan, attributes in plan_owners(graph):
            source = sources.get(plan["owner_relation"])
            if plan["owner_relation"] == "actual_worker_plan":
                source = next(
                    record for record in bundle["worker_actual_plans"]
                    if record["worker_pid"] == attributes["worker_pid"]
                )
            assert source is not None
            assert attributes["effective_settings"] == source.get("effective_settings", {})
            assert attributes["settings_snapshot_id"] == source.get("settings_snapshot_id")


@pytest.mark.parametrize("records_key,relation", [
    ("regional_plans", "regional_plan"),
    ("worker_actual_plans", "actual_worker_plan"),
    ("coordinator_task_plans", "coordinator_task_plan"),
])
def test_same_pid_different_sequences_keep_conflicting_budgets(records_key, relation):
    bundle, sources = bundle_with_statement_settings()
    first = sources[relation]
    second = deepcopy(first)
    second["backend_statement_sequence"] = 2
    second["settings_snapshot_id"] = "a" * 64
    second["effective_settings"] = settings("512MB", "8")
    bundle[records_key].append(second)
    owners = [
        (plan, attributes)
        for plan, attributes in plan_owners(build_logical_graph(bundle))
        if plan["owner_relation"] == relation
        and attributes.get("backend_statement_sequence") in (1, 2)
    ]
    assert len(owners) == 2
    assert len({plan["statement_id"] for plan, _ in owners}) == 2
    assert len({plan["backend_id"] for plan, _ in owners}) == 1
    for _, attributes in owners:
        source = first if attributes["backend_statement_sequence"] == 1 else second
        assert attributes["effective_settings"] == source["effective_settings"]
        assert attributes["settings_snapshot_id"] == source["settings_snapshot_id"]


def test_real_account_uses_native_budgets_from_same_pid_statement_owners():
    bundle, sources = bundle_with_statement_settings()
    first = sources["coordinator_task_plan"]
    first["effective_settings"] = settings("1024", "2")
    first["plan"] = {"Plan": {
        "Node Type": "Hash", "Actual Loops": 1, "Actual Rows": 1,
        "Peak Memory Usage": 2048,
        "Plans": [{
            "Node Type": "Sort", "Actual Loops": 1, "Actual Rows": 1,
            "Sort Space Type": "Memory", "Sort Space Used": 512,
        }],
    }}
    second = deepcopy(first)
    second["backend_statement_sequence"] = 2
    second["settings_snapshot_id"] = "a" * 64
    second["effective_settings"] = settings("4096", "4")
    bundle["coordinator_task_plans"].append(second)

    document = build_trace_document(bundle)
    replay = prepare_trace_document(json.loads(json.dumps(document)))
    assert document["document_id"] == replay["document_id"]
    expected = {1: (first, 1.0, 0.5), 2: (second, 0.125, 0.125)}
    for current in (document, replay):
        assert current["validation"]["valid"]
        nodes = {node["id"]: node for node in current["operator_execution_graph"]["nodes"]}
        records = [
            record for record in current["execution_account"]["ledgers"]["local_processing"]["records"]
            if record["owner_relation"] == "coordinator_task_plan"
        ]
        assert len(records) == 4
        assert len({record["backend_id"] for record in records}) == 1
        assert len({record["statement_id"] for record in records}) == 2
        for record in records:
            sequence = nodes[record["statement_id"]]["attributes"]["backend_statement_sequence"]
            source, hash_ratio, sort_ratio = expected[sequence]
            assert record["effective_settings"] == source["effective_settings"]
            assert record["settings_snapshot_id"] == source["settings_snapshot_id"]
            key, value = (
                ("peak_memory_to_hash_budget", hash_ratio)
                if record["operator_type"] == "Hash"
                else ("sort_memory_to_budget", sort_ratio)
            )
            ratio = record["ratios_and_conversions"][key]
            assert ratio["availability"] == "observed"
            assert ratio["value"] == pytest.approx(value)


@pytest.mark.parametrize("relation", [
    "gac_plan", "regional_plan", "actual_worker_plan", "coordinator_task_plan",
])
@pytest.mark.parametrize("missing", [
    ("settings_snapshot_id",),
    ("effective_settings",),
    ("settings_snapshot_id", "effective_settings"),
])
def test_missing_owner_fields_are_not_borrowed_or_synthesized(relation, missing):
    bundle, sources = bundle_with_statement_settings()
    source = sources[relation]
    borrowed = deepcopy(source)
    for key in missing:
        source.pop(key)
    if relation != "gac_plan":
        records_key = {
            "regional_plan": "regional_plans",
            "actual_worker_plan": "worker_actual_plans",
            "coordinator_task_plan": "coordinator_task_plans",
        }[relation]
        borrowed["backend_statement_sequence"] = 2
        bundle[records_key].append(borrowed)
    bundle["execution_context"] = {
        "target_backend_settings": {
            "gac": borrowed,
            "regional": [borrowed],
            "workers": [borrowed],
        },
        "postgres_nodes": {"ambient": {"effective_settings": settings("1GB", "16")}},
    }
    owners = [
        attributes
        for plan, attributes in plan_owners(build_logical_graph(bundle))
        if plan["owner_relation"] == relation
        and (relation == "gac_plan" or attributes.get("backend_statement_sequence") == 1)
    ]
    assert len(owners) == 1
    assert owners[0]["settings_snapshot_id"] == source.get("settings_snapshot_id")
    assert owners[0]["effective_settings"] == source.get("effective_settings", {})


@pytest.mark.parametrize("captured", [True, False])
def test_assembly_uses_selected_gac_statement_not_declared_context(tmp_path, captured):
    root = plan_document(
        {"Plan": {"Node Type": "Result", "Actual Rows": 1}}, "trace-a", 8000, 1.0
    )
    nested = {**deepcopy(root), "nesting_level": 1,
              "settings_snapshot_id": "b" * 64,
              "effective_settings": settings("1GB", "16")}
    if captured:
        root.update(settings_snapshot_id="a" * 64, effective_settings=settings("64MB", "2"))
    write_distributed_capture(tmp_path, {
        "gac-1": (
            {"node_id": "gac-1", "logical_region": "global", "node_role": "gac"},
            [nested, root],
        ),
    })
    context = {"target_backend_settings": {"gac": {
        "settings_snapshot_id": "c" * 64,
        "effective_settings": settings("2GB", "32"),
    }}}
    bundle = assemble_trace_bundle(tmp_path, trace_token="trace-a", execution_context=context)
    document = build_trace_document(bundle)
    plan, owner = next(
        item for item in plan_owners(document["operator_execution_graph"])
        if item[0]["owner_relation"] == "gac_plan"
    )
    assert plan["statement_id"] == plan["owner_node_id"]
    assert owner["effective_settings"] == root.get("effective_settings", {})
    assert owner["settings_snapshot_id"] == root.get("settings_snapshot_id")
    assert document["capture_context"]["effective_settings"] == owner["effective_settings"]
    assert document["capture_context"]["settings_snapshot_id"] == owner["settings_snapshot_id"]
    assert bundle["execution_context"]["target_backend_settings"] == context["target_backend_settings"]
