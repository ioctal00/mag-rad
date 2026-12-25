from __future__ import annotations

import copy
import unittest

from citracer.reconstruction.logical import build_logical_graph
from tests.fixtures import trace_bundle


class RegionalPlanIdentityTests(unittest.TestCase):
    def bundle(self, cursors=True):
        bundle = trace_bundle()
        branches = bundle['gac_plan']['Plan']['Plans']
        branches.append(copy.deepcopy(branches[0]))
        records = bundle['regional_plans']
        records.append(copy.deepcopy(records[0]))
        for index, (branch, record) in enumerate(zip(branches, records), 1):
            branch['Actual Loops'] = 1
            record['backend_statement_sequence'] = index
            record['regional_statement_instance_id'] = f'eu/backend/statement-{index}'
            if cursors:
                branch['Citracer Cursor Number'] = index
                record['fdw_cursor_number'] = index
        return bundle

    def test_equal_plans_are_not_shared_between_statement_instances(self):
        graph = build_logical_graph(self.bundle())
        roots = {edge['source']: edge['target'] for edge in graph['edges']
                 if edge['relation'] == 'regional_plan'}
        self.assertEqual(len(roots), 2)
        self.assertEqual(len(set(roots.values())), 2)
        for edge in graph['edges']:
            if edge['relation'] == 'citus_task':
                self.assertIn(edge['source'], roots.values())
        links = [edge for edge in graph['edges'] if edge['relation'] == 'dispatches_to']
        self.assertEqual(len(links), 2)
        self.assertEqual({edge['target'] for edge in links}, set(roots))

    def test_equal_plans_without_cursor_keep_attribution_ambiguous(self):
        graph = build_logical_graph(self.bundle(cursors=False))
        relations = [edge['relation'] for edge in graph['edges']]
        self.assertEqual(relations.count('regional_plan'), 2)
        self.assertEqual(relations.count('ambiguous_dispatch'), 2)
        self.assertNotIn('dispatches_to', relations)

    def test_input_order_does_not_change_scopes(self):
        bundle = self.bundle()
        before = build_logical_graph(bundle)
        bundle['regional_plans'].reverse()
        self.assertEqual(before, build_logical_graph(bundle))

    def test_internal_stages_are_distinct_across_statements(self):
        bundle = self.bundle()
        stage = {'nesting_level': 1, 'plan': {'Plan': {
            'Node Type': 'Sort', 'Actual Rows': 10, 'Temp Written Blocks': 2,
            'Plans': [{'Node Type': 'Seq Scan', 'Actual Rows': 10}]}}}
        for record in bundle['regional_plans']:
            record['citus_internal_stage_plans'] = [copy.deepcopy(stage), copy.deepcopy(stage)]
        graph = build_logical_graph(bundle)
        nodes = {node['id']: node for node in graph['nodes']}
        stages = [edge for edge in graph['edges'] if edge['relation'] == 'citus_internal_stage_plan']
        self.assertEqual(len(stages), 2)
        self.assertEqual(len({edge['target'] for edge in stages}), 2)
        for edge in stages:
            self.assertEqual(nodes[edge['target']]['attributes']['stage_observation_count'], 2)
        children = [edge['target'] for edge in graph['edges']
                    if edge['relation'] == 'plan_child' and edge['source'] in {e['target'] for e in stages}]
        self.assertEqual(len(children), 2)
        self.assertEqual(len(set(children)), 2)


if __name__ == '__main__':
    unittest.main()
