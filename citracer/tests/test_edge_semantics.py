from __future__ import annotations

import unittest

from citracer.core.edge_semantics import (
    build_edge_semantics,
    relation_contract_inventory,
    validate_edge_semantics,
)
from citracer.core.model import GraphBuilder, TraceContractError
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


def representative_role(pattern: str) -> str:
    return f"test{pattern[1:]}" if pattern.startswith("*") else pattern


class EdgeSemanticsTest(unittest.TestCase):
    def test_plan_hierarchy_and_tuple_flow_have_opposite_directions(self) -> None:
        graph = GraphBuilder()
        parent = graph.add_node("worker_operator", "parent", {})
        child = graph.add_node("worker_operator", "child", {})
        graph.add_edge(parent, child, "plan_child")

        edge = next(iter(graph.edges.values()))
        self.assertEqual(edge["semantics"]["hierarchy"], "source_parent")
        channels = {
            item["kind"]: item["direction"]
            for item in edge["semantics"]["channels"]
        }
        self.assertEqual(channels["dependency"], "source_to_target")
        self.assertEqual(channels["tuple_flow"], "target_to_source")

    def test_unknown_relation_is_rejected(self) -> None:
        graph = GraphBuilder()
        source = graph.add_node("trace", "source", {})
        target = graph.add_node("worker_execution", "target", {})
        with self.assertRaises(TraceContractError):
            graph.add_edge(source, target, "query_shape_specific_guess")

    def test_known_relation_rejects_wrong_endpoint_roles(self) -> None:
        graph = GraphBuilder()
        task = graph.add_node("citus_task", "task", {})
        operator = graph.add_node("worker_operator", "operator", {})
        with self.assertRaises(TraceContractError):
            graph.add_edge(task, operator, "plan_child")

    def test_every_registered_relation_has_a_valid_contract(self) -> None:
        for item in relation_contract_inventory():
            source_role = representative_role(item["source_roles"][0])
            target_role = representative_role(item["target_roles"][0])
            semantics = build_edge_semantics(
                str(item["relation"]), source_role, target_role
            )
            validate_edge_semantics(semantics)

    def test_trace_edges_are_typed_and_task_owns_worker_execution(self) -> None:
        document = build_trace_document(trace_bundle())
        graph = document["operator_execution_graph"]
        nodes = {node["id"]: node for node in graph["nodes"]}

        self.assertTrue(graph["edges"])
        self.assertTrue(all(edge.get("semantics") for edge in graph["edges"]))
        worker_edge = next(
            edge
            for edge in graph["edges"]
            if edge["relation"] == "actual_worker_execution"
        )
        self.assertEqual(nodes[worker_edge["source"]]["kind"], "citus_task")
        self.assertEqual(nodes[worker_edge["target"]]["kind"], "worker_execution")
        self.assertEqual(
            worker_edge["semantics"]["scope_transition"],
            "citus_task_to_worker_backend",
        )

    def test_task_payload_is_attached_to_the_worker_to_region_edge(self) -> None:
        document = build_trace_document(trace_bundle())
        task_edge = next(
            edge
            for edge in document["operator_execution_graph"]["edges"]
            if edge["relation"] == "citus_task"
        )
        flow = task_edge["attributes"]["data_flow"]
        self.assertEqual(flow["direction"], "target_to_source")
        self.assertEqual(flow["boundary"], "worker_to_regional_coordinator")
        self.assertEqual(flow["bytes"]["availability"], "observed")
        self.assertEqual(flow["bytes"]["value"], 800)


if __name__ == "__main__":
    unittest.main()
