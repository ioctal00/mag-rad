from copy import deepcopy

import pytest

from citracer.analysis.trace_terminology import endpoint, flow_kind, node_role


@pytest.mark.parametrize('old,new', [
    ('worker_to_region', 'worker_to_coordinator'),
    ('worker_to_reigon', 'worker_to_coordinator'),
    ('region_to_gac', 'coordinator_to_gac'),
    ('worker_to_region_repartition', 'worker_to_coordinator_repartition'),
    ('worker_to_worker_repartition', 'worker_to_worker_repartition'),
    ('unknown_future_boundary', 'unknown_future_boundary'),
    (None, None),
])
def test_boundary_aliases_are_exact_and_idempotent(old, new):
    assert flow_kind(old) == new
    assert flow_kind(new) == new


def test_endpoint_role_does_not_rename_region_or_change_source():
    source = {'role': 'regional_coordinator', 'region': 'eu',
              'node_id': 'regional_execution:123', 'worker': '10.0.0.1'}
    before = deepcopy(source)
    result = endpoint(source)
    assert source == before
    assert result == {**before, 'role': 'coordinator'}
    assert endpoint(result) == result
    assert node_role('regional_coordinator_task') == 'coordinator_task'
    assert node_role('worker') == 'worker'
