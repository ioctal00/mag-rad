from copy import deepcopy
import csv
import json
import re

import pytest

from citracer.analysis.physical_trace_view import (
    SCHEMA, export, flow_tables, interval_rows, project, segment_status, sha,
)
from citracer.analysis.trace_ir import write_csv
from citracer.analysis.trace_ir_schema import TABLE_COLUMNS


def fixture():
    t = {name: [] for name in TABLE_COLUMNS}
    def row(table, **values):
        r = dict.fromkeys(TABLE_COLUMNS[table])
        r.update(values)
        t[table].append(r)
        return r
    s = row('statements', plan_id='p0', owner_node_id='trace', layer='gac',
            temp_written_blocks=0, temp_written_bytes=0, operator_types=['Result'])
    t['gac'].append(s.copy())
    row('coordinators', coordinator_id='c1', plan_id='p1', root_operator_id='root',
        remote_task_count=0, worker_base_rows_scope='not_a_complete_direct_remote_task_scope')
    row('paths', path_id='f1', coordinator_id='c1', attribution='attributed', region='eu',
        coordinator_shared_by_paths=1, fdw_bytes=0, fdw_bytes_measurement={'availability':'observed','value':0},
        fetch_batches=2, fetch_size=100)
    return t


def boundary(identity, value=100, availability='observed', locality='remote', semantics='file', kind='worker_to_worker_repartition'):
    return {'boundary_id':identity, 'coordinator_id':None, 'kind':kind, 'region':'eu',
            'source':{'worker_ids':['w1'],'role':'worker'}, 'target':{'worker_ids':['w2'],'role':'worker'},
            'locality':locality, 'measurements':{'bytes':{'value':value,'availability':availability,
             'payload_semantics':semantics,'aggregation_law':'additive_across_nonduplicated_boundary_records'}},
            'provenance':{'artifact_lineage':{'transfer_batch_id':identity}}}


def test_missing_is_not_zero_and_sources_are_read_only():
    t = fixture()
    old = deepcopy(t)
    v = project(t)
    assert t == old
    assert v['local'][0]['temp_written_bytes'] == 0
    assert v['local'][0]['duration_ms'] is None
    assert v['timing_coverage'][0]['segment_status'] == 'absent'
    assert v['fdw'][0]['batch_detail'] == 'not_projected'
    assert v['fdw'][0]['fetch_batches'] == 2
    assert v['batches'] == []


def test_regions_survive_and_shared_work_gets_no_candidate_assignment():
    t = fixture()
    for region in ['eu', 'us']:
        t['statements'].append({'plan_id': region, 'layer': 'worker', 'region': region,
            'worker': 'same-name', 'worker_endpoint': '10.0.0.1', 'group_id': 'g',
            'attribution': 'group_scoped'})
        t['workers'].append({**dict.fromkeys(TABLE_COLUMNS['workers']),
                             'region': region, 'worker': 'same-name'})
        t['tasks'].append({**dict.fromkeys(TABLE_COLUMNS['tasks']),
                           'task_id': region, 'region': region})
    t['bindings'] = [{'group_id': 'g', 'evidence': {'candidate_regional_execution_refs': ['c1', 'c2']}}]
    v = project(t)
    nodes = [n for n in v['nodes'] if n['node_role'] == 'worker']
    assert len(nodes) == 2
    assert {n['region'] for n in nodes} == {'eu', 'us'}
    assert all(n['coordinator_ids'] == [] and n['group_ids'] == ['g'] for n in nodes)
    assert [r['region'] for r in v['workers']] == ['eu', 'us']
    assert [r['region'] for r in v['tasks']] == ['eu', 'us']
    assert {r['plan_id'] for r in v['locations']} == {'p0', 'eu', 'us'}
    assert len(v['locations']) == len(t['statements'])
    assert next(n for n in v['nodes'] if n['node_role'] == 'gac')['region'] is None


def test_coordinator_location_uses_attributed_endpoint_not_name_inference():
    t = fixture()
    t['paths'].append({**t['paths'][0], 'path_id': 'f2', 'coordinator_id': 'c2'})
    for i in [1, 2]:
        t['statements'].append({'plan_id': f'pc{i}', 'layer': 'coordinator', 'region': 'eu',
            'coordinator_id': f'c{i}', 'owner_node_id': f'c{i}'})
        t['entities'].append({'graph': 'operator_execution_graph', 'id': f'f{i}',
            'attributes': {'network_observation_ids': [f'o{i}']}})
        t['entities'].append({'graph': 'operator_execution_graph', 'id': f'o{i}',
            'attributes': {'local_address': '10.0.0.1', 'remote_address': '10.0.0.2'}})
    v = project(t)
    coords = [n for n in v['nodes'] if n['node_role'] == 'coordinator']
    assert len(coords) == 2
    assert {tuple(n['coordinator_ids']) for n in coords} == {('c1',), ('c2',)}
    assert len({n['node_uid'] for n in coords}) == 2
    assert all(n['endpoint_addresses'] == ['10.0.0.2'] for n in coords)
    assert all(n['node_name'] is None for n in coords)
    t['paths'][1]['attribution'] = 'unresolved'
    v = project(t)
    missing = next(n for n in v['nodes'] if n['coordinator_ids'] == ['c2'])
    assert missing['endpoint_addresses'] == []
    assert missing['location_basis'] == 'unavailable'


def test_unattributed_exchange_visible_without_assigning_only_coordinator():
    t = fixture()
    t['transfers'] = [boundary('a'),boundary('b',locality='local'),boundary('c',semantics='tcp')]
    flows, batches = flow_tables(t)
    assert len(flows) == 3 and len(batches) == 3
    assert all(r['coordinator_id'] is None and r['attribution']=='unresolved' for r in flows)
    assert {r['locality'] for r in flows} == {'remote','local'}


@pytest.mark.parametrize('old,new', [('worker_to_region','worker_to_coordinator'),
    ('region_to_gac','coordinator_to_gac'),
    ('worker_to_region_repartition','worker_to_coordinator_repartition')])
def test_historical_transfer_vocabulary_is_normalized_without_source_edits(old,new):
    t = fixture()
    b = boundary('x',kind=old)
    b['target']['role'] = 'regional_coordinator'
    t['transfers'] = [b]
    before = deepcopy(t)
    flow = project(t)['flows'][0]
    assert t == before
    assert flow['kind'] == new
    assert flow['target']['role'] == 'coordinator'
    assert flow['region'] == 'eu'


def test_legacy_coordinator_task_site_keeps_coordinator_reference():
    t = fixture()
    t['statements'].append({'plan_id': 'p1', 'owner_node_id': 'c1', 'layer': 'coordinator', 'region': 'eu'})
    t['tasks'].append({**dict.fromkeys(TABLE_COLUMNS['tasks']), 'task_id': 't1',
                      'coordinator_id': 'c1', 'execution_site': 'regional_coordinator'})
    row = project(t)['tasks'][0]
    assert row['execution_site'] == 'coordinator'
    assert row['node_identity_status'] == 'resolved'
    assert len(row['node_uids']) == 1


@pytest.mark.parametrize('missing', [None,0,10])
def test_partial_bytes_never_produce_false_total(missing):
    t=fixture()
    t['transfers']=[boundary('a'),boundary('b',missing,availability='unavailable')]
    for record in t['transfers']:
        record['coordinator_id'] = 'c1'
    flows,_=flow_tables(t)
    assert len(flows)==1
    assert flows[0]['bytes'] is None
    assert flows[0]['known_bytes_count']==1
    assert flows[0]['bytes_status']=='partial'


def test_overlapping_worker_addresses_in_one_region_have_scoped_machine_keys():
    t = fixture()
    for cid in ['c1', 'c2']:
        t['statements'].append({'plan_id': cid, 'owner_node_id': f'worker:{cid}',
            'layer': 'worker', 'region': 'eu', 'worker': 'worker-1',
            'worker_endpoint': '10.0.0.1:5432', 'coordinator_id': cid})
    v = project(t)
    workers = [r for r in v['nodes'] if r['node_role'] == 'worker']
    assert len(workers) == 2
    assert len({r['node_uid'] for r in workers}) == 2
    assert len({r['node_ref'] for r in workers}) == 2
    assert all('EU / S' in r['node_ref'] for r in workers)
    assert all(r['cluster_identity_status'] == 'unavailable' for r in v['identity_scopes']
               if r['scope_kind'] != 'global_execution')


def test_machine_keys_are_trace_scoped_and_order_independent():
    t = fixture()
    t['entities'].append({'graph': 'operator_execution_graph', 'id': 'trace:a', 'kind': 'trace'})
    for i in [1, 2]:
        t['statements'].append({'plan_id': f'p{i}', 'owner_node_id': f'w{i}', 'layer': 'worker',
                                'region': 'eu', 'worker_endpoint': f'10.0.0.{i}', 'coordinator_id': 'c1'})
    before = project(t)
    t['statements'].reverse()
    assert before['nodes'] == project(t)['nodes']
    t['entities'][-1]['id'] = 'trace:b'
    after = project(t)
    assert not ({n['node_uid'] for n in before['nodes']} & {n['node_uid'] for n in after['nodes']})


def test_flow_preserves_entity_ids_and_does_not_resolve_by_ip():
    t = fixture()
    t['statements'].append({'plan_id': 'pw', 'owner_node_id': 'wx', 'layer': 'worker',
        'region': 'eu', 'worker_endpoint': '10.0.0.1', 'coordinator_id': 'c1'})
    t['transfers'] = [boundary('a'), boundary('b'), boundary('c')]
    for r in t['transfers']:
        r['coordinator_id'] = 'c1'
        r['source'] = {'node_id': 'wx', 'worker': '10.0.0.1', 'role': 'worker'}
    t['transfers'][1]['source']['node_id'] = 'other-execution'
    t['transfers'][2]['source'].pop('node_id')
    v = project(t)
    assert len(v['flows']) == 3
    sources = {r['boundary_ids'][0]: r['source'] for r in v['flows']}
    assert sources['a']['node_identity_status'] == 'resolved'
    assert sources['b']['node_identity_status'] == 'unresolved'
    assert sources['c']['node_identity_status'] == 'unresolved'
    assert sources['a']['node_id'] == 'wx'
    assert sources['b']['node_id'] == 'other-execution'


def test_unscoped_same_named_exchange_endpoints_are_not_merged():
    t = fixture()
    t['transfers'] = [boundary('a'), boundary('b')]
    v = project(t)
    assert len(v['flows']) == 2
    assert len({e['endpoint_uid'] for e in v['endpoints']}) == 4
    assert all(e['node_identity_status'] == 'unresolved' for e in v['endpoints'])


def test_task_and_worker_references_follow_bindings_not_addresses():
    t = fixture()
    t['statements'].append({'plan_id': 'pw', 'owner_node_id': 'wx', 'layer': 'worker',
        'region': 'eu', 'worker_endpoint': '10.0.0.1', 'coordinator_id': 'c1'})
    t['tasks'] = [{**dict.fromkeys(TABLE_COLUMNS['tasks']), 'task_id': 't1',
                   'worker': '10.0.0.1', 'observed_worker_execution_ids': ['wx']}]
    t['workers'] = [{**dict.fromkeys(TABLE_COLUMNS['workers']),
                    'statement_ids': ['wx'], 'worker': 'different-display-alias'}]
    v = project(t)
    assert v['tasks'][0]['node_uids'] == v['workers'][0]['node_uids']
    assert v['tasks'][0]['node_identity_status'] == 'resolved'
    t['tasks'][0]['observed_worker_execution_ids'] = ['wx', 'missing']
    assert project(t)['tasks'][0]['node_identity_status'] == 'partial'


def test_proven_task_endpoints_can_roll_up_without_losing_entity_ids():
    t = fixture()
    t['statements'].append({'plan_id': 'pw', 'owner_node_id': 'wx', 'layer': 'worker',
        'region': 'eu', 'worker_endpoint': '10.0.0.1', 'coordinator_id': 'c1'})
    for i in [1, 2]:
        t['tasks'].append({**dict.fromkeys(TABLE_COLUMNS['tasks']), 'task_id': f't{i}',
                          'observed_worker_execution_ids': ['wx']})
        r = boundary(f'b{i}')
        r.update(coordinator_id='c1', source={'node_id': f't{i}', 'role': 'worker'})
        t['transfers'].append(r)
    v = project(t)
    assert len(v['flows']) == 1
    flow = v['flows'][0]
    assert flow['bytes'] == 200
    assert flow['source']['entity_ids'] == ['t1', 't2']
    assert flow['source']['node_identity_status'] == 'resolved'
    assert 'node_id' not in flow['source']


def test_duplicate_boundary_rejected():
    t=fixture()
    t['transfers']=[boundary('a'),boundary('a')]
    with pytest.raises(ValueError,match='Duplicate'):
        flow_tables(t)


def test_join_inputs_and_multisource_batch_are_not_split():
    t=fixture()
    t['transfers']=[boundary('a'),boundary('b')]
    t['transfers'][0]['source']['worker_ids']=['w1','w3']
    for name in ['a','b']:
        t['entities'].append({'graph':'intermediate_result_graph','id':name,'attributes':{
            'input_name':name,'result_set_ids':[name],'source_fragment_count':8,
            'fetch_timing':{'availability':'complete','busy_span_ms':12}}})
    flows,batches=flow_tables(t)
    assert len(flows)==2
    assert sorted(r['input_name'] for r in flows)==['a','b']
    assert flows[0]['source']['worker_ids']==['w1','w3']
    assert all(r['source_fragment_count']==8 and r['bytes']==100 for r in batches)


def test_shared_work_is_referenced_not_copied():
    t=fixture()
    t['paths'].append({**t['paths'][0],'path_id':'f2'})
    t['bindings']=[{'group_id':'g','evidence':{'candidate_regional_execution_refs':['c1','c2']}}]
    v=project(t)
    assert len(v['groups'])==1
    assert all(r['worker_base_rows'] is None for r in v['fdw'])


def test_parent_timing_is_not_stage_timing():
    t=fixture()
    t['statements'].append({**t['statements'][0], 'plan_id':'stage', 'layer':'coordinator_stage', 'duration_ms':100})
    t['intervals']=[{'plan_id':'stage','start_monotonic_ns':1,'end_monotonic_ns':2,'complete':True}]
    v=project(t)
    stage=next(r for r in v['local'] if r['plan_id']=='stage')
    assert stage['duration_ms'] is None
    assert stage['segment_status']=='not_stage_measurement'
    assert v['intervals']==[]


def test_offsets_are_per_plan_not_cross_host_wall_clock():
    a={'plan_id':'p1','clock':'monotonic','clock_boot_id':'b1','clock_namespace':'n',
       'start_monotonic_ns':1000000,'end_monotonic_ns':3000000,'complete':True}
    b={**a,'plan_id':'p2','clock_boot_id':'b2','start_monotonic_ns':5000000,'end_monotonic_ns':6000000}
    c={**a,'clock_boot_id':None}
    result=interval_rows([a,b,c])
    assert [r['start_offset_ms'] for r in result]==[0,0,None]
    assert [r['segment_duration_ms'] for r in result]==[2,1,None]


@pytest.mark.parametrize('rows,status', [([], 'absent'),
    ([{'start_monotonic_ns':2,'end_monotonic_ns':1,'complete':True}],'invalid'),
    ([{'start_monotonic_ns':1,'end_monotonic_ns':2,'complete':False}],'partial'),
    ([{'start_monotonic_ns':1,'end_monotonic_ns':2,'complete':True}],'complete')])
def test_interval_status_never_inferred_from_statement_duration(rows,status):
    assert segment_status(rows)==status


def test_export_contract_empty_tables_hashes_and_links(tmp_path):
    t=fixture()
    t['paths'][0]['fetch_batches'] = 194
    t['entities'].append({**dict.fromkeys(TABLE_COLUMNS['entities']),
        'graph': 'operator_execution_graph', 'id': 'f1',
        'attributes': {'fdw_fetch_coverage': {'status': 'complete'}}})
    transfer = boundary('missing-payload', value=None, availability='unavailable',
                        semantics='task_payload', kind='worker_to_coordinator')
    transfer['provenance'] = {}
    transfer['target'] = {'role': 'coordinator'}
    t['transfers'].append(transfer)
    r=dict.fromkeys(TABLE_COLUMNS['intervals'])
    r.update(plan_id='p0', complete=True, start_monotonic_ns=1, end_monotonic_ns=2)
    t['intervals'].append(r)
    src=tmp_path/'tir'
    out=tmp_path/'view'
    src.mkdir()
    (src/'README.md').write_text('# Source')
    for name,columns in TABLE_COLUMNS.items():
        write_csv(src/f'{name}.csv',t[name],columns)
    (src/'manifest.json').write_text(json.dumps({'sha256':{p.name:sha(p) for p in src.iterdir()}}))
    before={p.name:sha(p) for p in src.iterdir()}
    export(src,out)
    view = json.loads((out/'podaci/view.json').read_text())['tables']
    assert view['fdw'][0]['fetch_coverage'] == 'complete'
    assert view['fdw'][0]['fetch_batches'] == 194
    assert view['fdw'][0]['batch_detail'] == 'not_projected'
    assert view['batches'] == []
    assert len(view['flows']) == 1
    assert view['flows'][0]['bytes'] is None
    readme = (out/'README.md').read_text()
    assert '| FDW dohvat |' in readme
    assert 'ne svih taskova, planova i tokova putanje' in readme
    assert 'ne broj pojedinačno vremenski izmjerenih FDW batcheva' in readme
    for text in (readme, (out/'pregled/FLOWS.md').read_text()):
        assert 'B = ? znači da količina nije utvrđena' in text
        assert 'ne da prijenosa nema ili da je 0 B' in text
    assert 'globalno (GAC)' in (out/'pregled/LOCATIONS.md').read_text()
    assert {p.name for p in out.iterdir()} == {'README.md', 'pregled', 'podaci', 'meta'}
    manifest = json.loads((out/'meta/manifest.json').read_text())
    assert manifest['checksum_base'] == '..'
    for name, digest in manifest['sha256'].items():
        assert sha(out/name) == digest
    assert before=={p.name:sha(p) for p in src.iterdir()}
    for name,fields in SCHEMA.items():
        with (out/'podaci'/f'{name}.csv').open() as f:
            assert next(csv.reader(f))==list(fields)
    for p in out.rglob('*.md'):
        assert not re.search(r'[^\n]\n## ', p.read_text()), p
        for target in re.findall(r'\]\(([^)]+)\)',p.read_text()):
            assert (p.parent/target.split('#')[0]).exists()
    with pytest.raises(ValueError,match='empty'):
        export(src,out)
    with pytest.raises(ValueError,match='overlap'):
        export(src,src/'child')


def test_input_checksums_reject_changed_csv(tmp_path):
    src=tmp_path/'tir'
    src.mkdir()
    (src/'manifest.json').write_text(json.dumps({'sha256':{'gac.csv':'wrong'}}))
    (src/'gac.csv').write_text('changed')
    with pytest.raises(ValueError,match='checksum'):
        export(src,tmp_path/'view')
