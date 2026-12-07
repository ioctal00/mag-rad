"""Fixed, typed physical tables over an existing TIR, without new attribution."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path

from citracer.analysis.trace_ir import md_table, write_csv
from citracer.analysis.trace_ir_schema import FIELDS, TABLE_COLUMNS
from citracer.analysis.trace_view import coordinator_role, project as summary_view
from citracer.analysis.trace_view import worker_summary
from citracer.analysis.trace_terminology import endpoint as canonical_endpoint, flow_kind, node_role


# These are presentation contracts, not a new set of model features.
COMMON = ('coordinator_id', 'phase_id', 'group_id')
NODE_LINK = ('node_uids', 'node_identity_status')
VIEW_SCHEMA = 'physical-trace-view-v2'
SCHEMA = {
    'fdw': ('path_id', 'region', 'coordinator_id', *NODE_LINK, 'attribution',
            'coordinator_shared_by_paths', 'fdw_emitted_rows', 'fetched_rows', 'fdw_bytes',
            'fdw_bytes_status', 'fetch_batches', 'fetch_size', 'fetch_utilization',
            'replay_factor', 'rescan_count', 'local_rescan_count',
            'fetch_coverage', 'batch_detail', 'worker_base_rows', 'worker_to_output_ratio'),
    'local': ('plan_id', 'statement_id', 'owner_node_id', 'backend_id', 'region', 'worker', 'layer', *NODE_LINK, *COMMON, 'root_type', 'operator_types',
              'role_status', 'output_rows', 'intermediate_read_rows',
              'shared_read_blocks', 'shared_hit_blocks', 'shared_read_share',
              'temp_read_blocks', 'temp_written_blocks', 'temp_written_bytes',
              'duration_ms', 'timing_source', 'segment_count', 'segment_status'),
    'groups': ('group_id', 'candidate_coordinator_ids'),
    'commands': ('coordinator_id', 'plan_id', 'region', *NODE_LINK, 'planned_task_count', 'captured_task_count',
                  'remote_task_count', 'observed_worker_count', 'task_plan_coverage', 'role_status'),
    'workers': (*COMMON, 'region', 'worker', *NODE_LINK, 'input_kind', 'attribution', 'statement_count',
                'observed_task_count', 'base_rows', 'base_rows_share',
                'intermediate_read_rows', 'temp_read_blocks', 'temp_written_blocks',
                'temp_written_share', 'aggregation_status', 'statement_ids'),
    'tasks': ('task_id', *COMMON, 'region', 'worker', *NODE_LINK, 'execution_site', 'input_kind',
              'payload_bytes', 'payload_status', 'base_rows', 'temp_written_blocks',
              'statement_duration_ms', 'statement_timing_source', 'measurement_binding', 'observed_worker_execution_ids'),
    'budgets': ('plan_id', 'name', 'setting'),
    'task_distributions': (*COMMON, 'input_kind', 'population', 'metric', 'unit',
                           'timing_source', 'n', 'known_n', 'p50', 'p95', 'maximum', 'coverage'),
    'flows': ('flow_id', 'region', 'coordinator_id', 'phase_id', 'attribution', 'kind', 'input_name', 'result_set_ids',
              'source', 'target', 'locality', 'byte_semantics', 'record_count',
              'known_bytes_count', 'bytes', 'bytes_status', 'boundary_ids'),
    'batches': ('boundary_id', 'flow_id', 'batch_id', 'source_fragment_count',
                'bytes', 'bytes_status', 'busy_span_ms', 'timing_status'),
    'operations': ('plan_id', 'operator_id', 'operator_type', 'join_type', 'strategy',
                   'sort_method', 'output_rows', 'temp_written_blocks',
                   'peak_memory_kb', 'hash_batches', 'disk_usage_kb'),
    'intervals': (*TABLE_COLUMNS['intervals'], 'start_offset_ms', 'end_offset_ms', 'segment_duration_ms'),
    'timing_coverage': ('plan_id', 'layer', 'region', 'worker', *NODE_LINK, *COMMON, 'segment_count',
                        'segment_status', 'duration_ms', 'timing_source'),
    'nodes': ('node_uid', 'node_ref', 'identity_scope_id', 'region', 'node_role', 'node_name', 'endpoint_addresses',
              'location_basis', 'coordinator_ids', 'group_ids', 'plan_count'),
    'identity_scopes': ('identity_scope_id', 'scope_ref', 'scope_kind', 'source_scope_id', 'region', 'cluster_identity_status'),
    'endpoints': ('endpoint_uid', 'endpoint_ref', 'flow_id', 'endpoint_side', *NODE_LINK, 'region', 'endpoint_evidence'),
    'locations': ('plan_id', 'node_uid', 'node_ref', 'identity_scope_id', 'region', 'layer', *COMMON, 'attribution'),
}
EXTRA = {
    'source': ('JSON', 'Izvorni opis kraja toka uz endpoint_uid i node_uids. Za povezivanje koristiti reference, ne worker/IP oznaku.'),
    'target': ('JSON', 'Ciljni opis kraja toka uz endpoint_uid i node_uids. Prazan node_uids uz unresolved ne dokazuje odsustvo čvora.'),
    'node_uid': ('ID', 'Mašinski identitet opažene lokacije unutar traga i izvršnog opsega. Nije trajni ID fizičkog servera. IP i region nisu ključ.'),
    'node_uids': ('JSON list', 'Reference na nodes.node_uid, samo preko dokaznih veza. Više referenci se ne svodi proizvoljno na jedan čvor.'),
    'node_identity_status': ('enum', 'resolved / partial / unresolved. Resolved znači razriješenu lokacijsku referencu, ne potvrđen inventarski identitet klastera.'),
    'identity_scope_id': ('ID', 'Mašinski identitet opsega unutar izvornog traga. Različite naredbe i grupe nisu isti klaster samo zato što imaju istu adresu.'),
    'scope_ref': ('label', 'Kratka oznaka izvršnog opsega S1, S2... Važi unutar izvoza.'),
    'scope_kind': ('enum', 'global_execution / coordinator_execution / execution_group / unresolved_execution.'),
    'source_scope_id': ('ID', 'Izvorni identitet naredbe, grupe ili nerazriješenog vlasnika plana.'),
    'cluster_identity_status': ('enum', 'unavailable / not_applicable. Ovaj historijski TIR ne pruža provjeren globalni identitet klastera.'),
    'endpoint_uid': ('ID', 'Identitet opaženog kraja toka u ovom tragu. Nerazriješen endpoint nije identitet servera.'),
    'endpoint_ref': ('label', 'Kratka oznaka E1, E2... za kraj toka koji se može otvoriti u mapi.'),
    'endpoint_side': ('enum', 'source / target.'),
    'endpoint_evidence': ('JSON', 'Izvorni opis kraja toka iz TIR-a, uključujući node_id kada postoji. Nije globalni ključ servera.'),
    'node_ref': ('label', 'Čitljiva oznaka, npr. EU / S1 / W1. S je izvršni opseg, W worker, K koordinator. Mašinska referenca je node_uid.'),
    'node_role': ('enum', 'gac / coordinator / worker / unknown. Interni plan i lokalni task koordinatora ostaju koordinatorski posao.'),
    'node_name': ('text', 'Zapisano ime workera. Za koordinator i GAC ne izvodimo hostname iz IP adrese ili backend stringa.'),
    'endpoint_addresses': ('JSON list', 'Zapisani worker endpoint ili adrese iz povezanih FDW opažanja. Više adresa ostaje lista, ne biramo proizvoljno jednu. FDW adresa može predstavljati proxy.'),
    'location_basis': ('enum', 'statement_endpoint / fdw_remote_endpoint / fdw_local_endpoint / unavailable. Porijeklo lokacije, ne ocjena atribucije rada.'),
    'coordinator_ids': ('JSON list', 'Jednoznačno pripisane naredbe čiji planovi koriste ovu opaženu lokaciju. Kandidati zajedničke grupe nisu dodani kao potvrđene naredbe.'),
    'group_ids': ('JSON list', 'Grupe zajedničkog rada zabilježene na lokaciji.'),
    'plan_count': ('count', 'Broj snimljenih planova vezanih za lokaciju. Nije broj taskova niti nezavisnih izvršenja.'),
    'fdw_bytes_status': ('status', 'Dostupnost bajtova iz originalnog mjernog omotača.'),
    'rescan_count': ('count', 'Broj ponovnih skeniranja, samo iz jedne povezane FDW network observation.'),
    'fetch_coverage': ('status', 'Izvorna pokrivenost FDW dohvata. complete važi samo za taj dohvat, ne za potpunost taskova, planova, tokova ili vremenskih intervala putanje.'),
    'fetch_batches': ('count', 'Broj opaženih FDW fetch poziva. Nije broj pojedinačno vremenski izmjerenih batcheva.'),
    'batch_detail': ('enum', 'not_projected: pojedinačni FDW batch intervali nisu izvezeni. Broj fetch poziva ih ne nadomješta.'),
    'role_status': ('enum', 'citus_root / local_above_citus / unknown / not_applicable. Samo planski dokaz.'),
    'observed_worker_count': ('count', 'Broj identifikovanih workera u pripisanim opsezima naredbe, ne konfigurirana veličina klastera.'),
    'payload_status': ('status', 'Dostupnost result-field payload mjerenja taska, ne TCP bajtova.'),
    'flow_id': ('ID', 'Lokalni stabilni indeks grupe istih krajeva, naredbe, mehanizma, lokalnosti i bajtovne semantike.'),
    'input_name': ('text', 'Izvorna oznaka ulaza razmjene, npr. events ili users. Ne miješaju se dvije strane razmjene.'),
    'result_set_ids': ('JSON list', 'Identiteti skupa međurezultata. Različiti skupovi ostaju odvojeni tokovi.'),
    'boundary_ids': ('JSON list', 'Tačni TIR boundary_id zapisi grupisani u tok. Omogućava povrat do dokaza bez gubljenja članstva.'),
    'byte_semantics': ('text', 'Izvorna definicija bajtova. Različite definicije se nikad ne sabiraju.'),
    'record_count': ('count', 'Broj jedinstvenih graničnih zapisa, nije uvijek broj batcheva.'),
    'known_bytes_count': ('count', 'Broj graničnih zapisa s validnim observed bajtovima.'),
    'bytes_status': ('enum', 'observed / partial / unavailable / not_additive. Zbir postoji samo za sve poznate i aditivne zapise.'),
    'batch_id': ('ID', 'Identitet stvarnog transfer_batch iz intermediate_result_graph, ne FDW fetch poziv.'),
    'source_fragment_count': ('count', 'Broj fragmenata u batchu iz izvora. Bajtovi se ne dijele proizvoljno po fragmentima.'),
    'busy_span_ms': ('ms', 'Izvorna unija fetch intervala ovog batcha. Nije TCP trajanje niti sabirljivi dio trajanja upita.'),
    'timing_status': ('status', 'Izvorna dostupnost batch fetch vremena.'),
    'segment_count': ('count', 'Broj zabilježenih executor segmenata za plan. Nula zapisa ne znači nula trajanja.'),
    'start_offset_ms': ('ms', '(start_monotonic_ns - prvi opaženi start istog plana i sata) / 1e6. Svaki plan ima vlastitu nulu, ne zajedničku globalnu osu.'),
    'end_offset_ms': ('ms', '(end_monotonic_ns - isti lokalni početak) / 1e6. Samo za poznate clock, boot i namespace i validne granice.'),
    'segment_duration_ms': ('ms', '(end_monotonic_ns - start_monotonic_ns) / 1e6. Executor poziv, ne CPU i ne cijeli task lifecycle.'),
    'segment_status': ('enum', 'absent / partial / complete / invalid / not_stage_measurement. Complete je izvorna oznaka uz validne monotone granice, ne dokaz poravnanja hostova. Internom koordinatorskom planu ne kopiramo vrijeme roditeljske naredbe.'),
    'join_type': ('text', 'Izvorni Join Type, ne klasifikator distribuirane strategije.'),
    'strategy': ('text', 'Izvorna Strategy operatora, bez izvedene ocjene troška.'),
    'sort_method': ('text', 'Izvorni Sort Method.'),
    'peak_memory_kb': ('kB', 'Izvorni Peak Memory Usage operatora, ne ukupni RAM procesa.'),
    'hash_batches': ('count', 'Izvorni Hash Batches, ne FDW batchevi.'),
    'disk_usage_kb': ('kB', 'Izvorni Disk Usage operatora, ne kumulativni temp upis.'),
}
NUMERIC = {'count', 'integer', 'row emissions', 'ms', 'blocks', 'B', 'ratio',
           'rows/fetch', 'B/row emission', 'metric unit', 'number', 's', 'ns'}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(source):
    manifest = json.loads((source / 'manifest.json').read_text())
    tables = {}
    for name, fields in TABLE_COLUMNS.items():
        path = source / f'{name}.csv'
        if sha(path) != manifest['sha256'].get(path.name):
            raise ValueError(f'TIR checksum mismatch: {name}')
        with path.open(newline='') as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != fields:
                raise ValueError(f'TIR schema mismatch: {name}')
            rows = []
            for raw in reader:
                row = {}
                for k, v in raw.items():
                    unit = FIELDS[k][0]
                    if not v:
                        value = None
                    elif unit == 'boolean':
                        if v.lower() not in {'true', 'false'}:
                            raise ValueError(f'Invalid boolean: {name}.{k}')
                        value = v.lower() == 'true'
                    elif unit in NUMERIC or unit in {'JSON', 'JSON list'}:
                        value = json.loads(v)
                    elif 'JSON' in unit and v.startswith(('{', '[')):
                        value = json.loads(v)
                    else:
                        value = v
                    if unit in NUMERIC and value is not None and not finite(value):
                        raise ValueError(f'Invalid numeric value: {name}.{k}')
                    row[k] = value
                rows.append(row)
            tables[name] = rows
    return tables, manifest


def finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def measured(m):
    return m.get('value') if m.get('availability') == 'observed' and finite(m.get('value')) else None


def take(row, fields):
    return {k: row.get(k) for k in fields}


def flow_tables(tables, node_index=None):
    groups = defaultdict(list)
    identities = set()
    entities = {(e['graph'], e['id']): e.get('attributes') or {} for e in tables['entities']}
    tasks = {t['task_id']: t for t in tables['tasks']}
    for t in tables['transfers']:
        if t['boundary_id'] in identities:
            raise ValueError('Duplicate transfer boundary')
        identities.add(t['boundary_id'])
        m = (t.get('measurements') or {}).get('bytes') or {}
        sem = m.get('byte_semantics') or m.get('payload_semantics') or m.get('metric_definition_id')
        # Keep endpoint sets as sets, never distribute a multi-source batch's bytes.
        def endpoint(value):
            value = canonical_endpoint(value)
            known = (node_index or {}).get(value.get('node_id'))
            if known:
                return {'node_uids': sorted(known), 'role': value.get('role'), 'region': value.get('region')}
            if 'worker_ids' in value:
                value['worker_ids'] = sorted(value['worker_ids'])
            return value
        provenance = t.get('provenance') or {}
        coord_exec_ids = tuple(provenance.get('coordinator_execution_ids') or ())
        batch_id = provenance.get('artifact_lineage', {}).get('transfer_batch_id')
        batch = entities.get(('intermediate_result_graph', batch_id), {})
        key = (t.get('region'), t.get('coordinator_id'), flow_kind(t['kind']),
               json.dumps(endpoint(t['source']), sort_keys=True),
               json.dumps(endpoint(t['target']), sort_keys=True), t.get('locality'), sem,
               tasks.get(provenance.get('task_id'), {}).get('phase_id'),
               batch.get('input_name'), json.dumps(sorted(batch.get('result_set_ids') or [])),
               None if t.get('coordinator_id') else (coord_exec_ids if coord_exec_ids else t['boundary_id']))
        groups[key].append(t)
    flows, batches = [], []
    for i, (key, records) in enumerate(sorted(groups.items(), key=lambda kv: str(kv[0])), 1):
        fid = f'X{i}'
        ms = [(r.get('measurements') or {}).get('bytes') or {} for r in records]
        values = [measured(m) for m in ms]
        known = sum(v is not None for v in values)
        additive = all(m.get('aggregation_law') == 'additive_across_nonduplicated_boundary_records' for m in ms)
        complete = known == len(records)
        status = ('not_additive' if not additive else 'observed' if complete else
                  'partial' if known else 'unavailable')
        is_attributed = bool(
            key[1] or any((r.get('provenance') or {}).get('coordinator_execution_ids') for r in records)
        )
        flows.append(dict(zip(('region', 'coordinator_id', 'kind', 'source', 'target', 'locality', 'byte_semantics'),
                              (*key[:3], json.loads(key[3]), json.loads(key[4]), *key[5:7])),
                          flow_id=fid, attribution='attributed' if is_attributed else 'unresolved',
                          phase_id=key[7], input_name=key[8], result_set_ids=json.loads(key[9]),
                          boundary_ids=[r['boundary_id'] for r in records],
                          record_count=len(records), known_bytes_count=known,
                          bytes=sum(values) if complete and additive else None, bytes_status=status))
        for side in ['source', 'target']:
            if flows[-1][side].get('node_uids'):
                ids = sorted({r[side]['node_id'] for r in records if r[side].get('node_id')})
                flows[-1][side]['entity_ids'] = ids
                if len(ids) == 1:
                    flows[-1][side]['node_id'] = ids[0]
        for r, m in zip(records, ms):
            batch_id = (r.get('provenance') or {}).get('artifact_lineage', {}).get('transfer_batch_id')
            if not batch_id:
                continue
            a = entities.get(('intermediate_result_graph', batch_id), {})
            timing = a.get('fetch_timing') or {}
            duration = timing.get('busy_span_ms')
            batches.append({'boundary_id': r['boundary_id'], 'flow_id': fid,
                            'batch_id': batch_id, 'source_fragment_count': a.get('source_fragment_count'),
                            'bytes': measured(m), 'bytes_status': 'observed' if measured(m) is not None else 'unavailable',
                            'busy_span_ms': duration if finite(duration) and timing.get('availability') in {'complete', 'observed'} else None,
                            'timing_status': timing.get('availability', 'unavailable')})
    return flows, batches


def segment_status(rows):
    if not rows:
        return 'absent'
    for r in rows:
        start, end = r.get('start_monotonic_ns'), r.get('end_monotonic_ns')
        if not finite(start) or not finite(end) or end < start:
            return 'invalid'
    return 'complete' if all(r.get('complete') is True for r in rows) else 'partial'


def interval_rows(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[(r['plan_id'], r.get('clock'), r.get('clock_boot_id'), r.get('clock_namespace'))].append(r)
    output=[]
    for key, group in groups.items():
        valid=all(key) and segment_status(group) != 'invalid'
        origin=min(r['start_monotonic_ns'] for r in group) if valid else None
        for r in group:
            row=take(r,SCHEMA['intervals'])
            if valid:
                row.update(start_offset_ms=(r['start_monotonic_ns']-origin)/1e6,
                           end_offset_ms=(r['end_monotonic_ns']-origin)/1e6,
                           segment_duration_ms=(r['end_monotonic_ns']-r['start_monotonic_ns'])/1e6)
            output.append(row)
    return output


def identity_uid(kind, *values):
    payload = json.dumps(values, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return f'{kind}:' + hashlib.sha256(payload.encode()).hexdigest()


def trace_namespace(tables):
    traces = sorted(e['id'] for e in tables['entities']
                    if e.get('graph') == 'operator_execution_graph' and e.get('kind') == 'trace')
    if traces:
        return traces
    # Legacy fixtures/projections without a trace entity remain isolated by content.
    return identity_uid('tir-content', tables)


def location_tables(tables, local):
    entities = {(e['graph'], e['id']): e.get('attributes') or {} for e in tables['entities']}
    remote, gac = defaultdict(set), set()
    for path in tables['paths']:
        a = entities.get(('operator_execution_graph', path['path_id']), {})
        for oid in a.get('network_observation_ids', []):
            obs = entities.get(('operator_execution_graph', oid), {})
            if obs.get('local_address'):
                gac.add(obs['local_address'])
            if path.get('attribution') == 'attributed' and obs.get('remote_address'):
                coord_ids = ([path['coordinator_id']] if path.get('coordinator_id')
                             else list(path.get('candidate_coordinator_ids') or []))
                for cid in coord_ids:
                    remote[cid].add(obs['remote_address'])
    originals = {s['plan_id']: s for s in tables['statements']}
    groups = defaultdict(list)
    scopes = {}
    namespace = trace_namespace(tables)
    for row in local:
        s = originals[row['plan_id']]
        role = ('coordinator' if row['layer'] in {'coordinator', 'coordinator_stage', 'coordinator_task'}
                else row['layer'] if row['layer'] in {'gac', 'worker'} else 'unknown')
        addresses, basis = [], 'unavailable'
        name = s.get('worker') if role == 'worker' else None
        if role == 'worker' and s.get('worker_endpoint'):
            addresses, basis = [s['worker_endpoint']], 'statement_endpoint'
        elif role == 'coordinator' and remote.get(row.get('coordinator_id')):
            addresses, basis = sorted(remote[row['coordinator_id']]), 'fdw_remote_endpoint'
        elif role == 'gac' and gac:
            addresses, basis = sorted(gac), 'fdw_local_endpoint'
        if role == 'gac':
            scope_kind, source_id = 'global_execution', s.get('owner_node_id')
        elif row.get('coordinator_id'):
            scope_kind, source_id = 'coordinator_execution', row['coordinator_id']
        elif row.get('group_id'):
            scope_kind, source_id = 'execution_group', row['group_id']
        else:
            scope_kind, source_id = 'unresolved_execution', s.get('owner_node_id') or row['plan_id']
        scope_id = identity_uid('scope', namespace, scope_kind, source_id, row.get('region'))
        scopes[scope_id] = {'identity_scope_id': scope_id, 'scope_kind': scope_kind,
                            'source_scope_id': source_id, 'region': row.get('region'),
                            'cluster_identity_status': 'not_applicable' if role == 'gac' else 'unavailable'}
        # Addresses identify locations only within a proven execution scope.
        key = (row.get('region'), role, name, tuple(addresses), basis, scope_id,
               s.get('owner_node_id') if not addresses else None)
        groups[key].append(row)
    nodes, locations = [], []
    for i, (key, rows) in enumerate(sorted(groups.items(), key=lambda item: str(item[0])), 1):
        ref = f'N{i}'
        uid = identity_uid('node', namespace, key)
        nodes.append({'node_uid': uid, 'node_ref': ref, 'identity_scope_id': key[5],
                      'region': key[0], 'node_role': key[1], 'node_name': key[2],
                      'endpoint_addresses': list(key[3]), 'location_basis': key[4],
                      'coordinator_ids': sorted({r['coordinator_id'] for r in rows if r.get('coordinator_id')}),
                      'group_ids': sorted({r['group_id'] for r in rows if r.get('group_id')}),
                      'plan_count': len(rows)})
        for row in rows:
            locations.append({**take(row, SCHEMA['locations']), 'node_ref': ref, 'node_uid': uid,
                              'identity_scope_id': key[5],
                              'attribution': originals[row['plan_id']].get('attribution')})
    scope_rows = sorted(scopes.values(), key=lambda r: (str(r['region']), r['scope_kind'], str(r['source_scope_id'])))
    for i, row in enumerate(scope_rows, 1):
        row['scope_ref'] = f'S{i}'
    scope_labels = {r['identity_scope_id']: r['scope_ref'] for r in scope_rows}
    counts = defaultdict(int)
    for node in nodes:
        sid, role = node['identity_scope_id'], node['node_role']
        counts[(sid, role)] += 1
        prefix = {'worker': 'W', 'coordinator': 'K', 'gac': 'GAC'}.get(role, 'N')
        node['node_ref'] = ('GAC' if role == 'gac' else
                            f"{(node['region'] or '?').upper()} / {scope_labels[sid]} / {prefix}{counts[(sid, role)]}")
    node_labels = {n['node_uid']: n['node_ref'] for n in nodes}
    for row in locations:
        row['node_ref'] = node_labels[row['node_uid']]
    scope_order = {r['identity_scope_id']: i for i, r in enumerate(scope_rows)}
    nodes.sort(key=lambda n: (scope_order[n['identity_scope_id']], n['node_role'], n['node_ref']))
    return nodes, locations, scope_rows


def attach_node_references(tables, result):
    by_plan = {r['plan_id']: r['node_uid'] for r in result['locations']}
    by_entity = defaultdict(set)
    for r in tables['statements']:
        if r.get('owner_node_id'):
            by_entity[r['owner_node_id']].add(by_plan[r['plan_id']])
    for r in result['commands']:
        if r['plan_id'] in by_plan:
            by_entity[r['coordinator_id']].add(by_plan[r['plan_id']])
    for r in tables['operators']:
        if r.get('plan_id') in by_plan:
            by_entity[r['operator_id']].add(by_plan[r['plan_id']])

    def links(ids):
        ids = list(ids)
        known = [by_entity.get(i, set()) for i in ids]
        return {'node_uids': sorted(set().union(*known)) if known else [],
                'node_identity_status': ('resolved' if known and all(known) else
                                         'partial' if any(known) else 'unresolved')}

    for task in result['tasks']:
        ids = task.get('observed_worker_execution_ids') or []
        if not ids and task.get('execution_site') == 'coordinator':
            ids = [task.get('coordinator_id')]
        task.update(links(ids))
        # Incomplete evidence must not turn into a complete endpoint resolution.
        if task['node_identity_status'] == 'resolved':
            by_entity[task['task_id']].update(task['node_uids'])
    for table in ['local', 'commands', 'timing_coverage']:
        for r in result[table]:
            uid = by_plan.get(r['plan_id'])
            r.update(node_uids=[uid] if uid else [], node_identity_status='resolved' if uid else 'unresolved')
    for r in result['workers']:
        r.update(links(r.get('statement_ids') or []))
    paths_by_id = {p['path_id']: p for p in tables['paths']}
    for r in result['fdw']:
        src_path = paths_by_id.get(r.get('path_id'), {})
        coord_ids = ([r['coordinator_id']] if r.get('coordinator_id')
                     else list(src_path.get('candidate_coordinator_ids') or []))
        r.update(links(coord_ids if r.get('attribution') == 'attributed' else []))
    result['flows'], result['batches'] = flow_tables(tables, by_entity)
    namespace = trace_namespace(tables)
    endpoints = []
    node_regions = {r['node_uid']: r['region'] for r in result['nodes']}
    for flow in result['flows']:
        for side in ['source', 'target']:
            evidence = flow[side]
            # An IP/name match, even within one region, is not an identity edge.
            refs = ({'node_uids': evidence['node_uids'], 'node_identity_status': 'resolved'}
                    if evidence.get('node_uids') else
                    links(evidence['node_ids'] if evidence.get('node_ids')
                          else ([evidence['node_id']] if evidence.get('node_id') else [])))
            uid = identity_uid('endpoint', namespace, sorted(flow['boundary_ids']), side)
            regions = {node_regions[n] for n in refs['node_uids']}
            region = (next(iter(regions)) if len(regions) == 1 else
                      None if evidence.get('role') == 'gac' else evidence.get('region') or flow.get('region'))
            endpoints.append({'endpoint_uid': uid, 'flow_id': flow['flow_id'], 'endpoint_side': side,
                              'region': region,
                              'endpoint_evidence': dict(evidence), **refs})
            flow[side] = {**evidence, 'endpoint_uid': uid, **refs}
    for i, row in enumerate(sorted(endpoints, key=lambda r: r['endpoint_uid']), 1):
        row['endpoint_ref'] = f'E{i}'
    result['endpoints'] = endpoints


def project(tables):
    out = {name: [] for name in SCHEMA}
    old = summary_view(tables)
    out['fdw'] = [take(p, SCHEMA['fdw']) for p in old['paths']]
    paths = {p['path_id']: p for p in tables['paths']}
    entities = {(e['graph'], e['id']): e.get('attributes') or {} for e in tables['entities']}
    for p in out['fdw']:
        src = paths[p['path_id']]
        a = entities.get(('operator_execution_graph', p['path_id']), {})
        obs = [entities[('operator_execution_graph', oid)] for oid in a.get('network_observation_ids', [])
               if ('operator_execution_graph', oid) in entities]
        p.update(fetch_batches=src.get('fetch_batches'), fetch_size=src.get('fetch_size'),
                 fetched_rows=src.get('fetched_rows'),
                 fetch_utilization=src.get('fetch_utilization'),
                 replay_factor=src.get('replay_factor'),
                 rescan_count=obs[0].get('rescan_count') if len(obs) == 1 else None,
                 local_rescan_count=(
                     src.get('local_rescan_count')
                     if src.get('local_rescan_count') is not None
                     else (obs[0].get('local_rescan_count') if len(obs) == 1 else None)
                 ),
                 fetch_coverage=(a.get('fdw_fetch_coverage') or {}).get('status'), batch_detail='not_projected')
    coords = {r['plan_id']: r for r in tables['coordinators']}
    coord_ids = {r['coordinator_id'] for r in tables['coordinators']}
    for c in tables['coordinators']:
        out['commands'].append({**take(c, SCHEMA['commands']),
                                'observed_worker_count':worker_summary(tables,c)['observed_worker_count'],
                                'role_status':coordinator_role(tables,c)['status']})
    groups = defaultdict(set)
    for b in tables['bindings']:
        if b.get('group_id'):
            groups[b['group_id']].update((b.get('evidence') or {}).get('candidate_regional_execution_refs', []))
    out['groups'] = [{'group_id': g, 'candidate_coordinator_ids': sorted(ids)} for g, ids in sorted(groups.items())]
    intervals = defaultdict(list)
    for r in tables['intervals']:
        intervals[r['plan_id']].append(r)
    for s in tables['statements']:
        row = take(s, SCHEMA['local'])
        if s['plan_id'] in coords:
            row['coordinator_id'] = coords[s['plan_id']]['coordinator_id']
        elif s['layer'] == 'coordinator_stage' and s.get('owner_node_id') in coord_ids:
            row['coordinator_id'] = s['owner_node_id']
        if s['layer'] == 'coordinator_stage':
            row.update(duration_ms=None, timing_source='owner_duration_not_stage_measurement')
        row['role_status'] = (coordinator_role(tables, coords[s['plan_id']])['status']
                              if s['plan_id'] in coords else 'not_applicable')
        stage = s['layer'] == 'coordinator_stage'
        row.update(segment_count=0 if stage else len(intervals[s['plan_id']]),
                   segment_status='not_stage_measurement' if stage else segment_status(intervals[s['plan_id']]))
        out['local'].append(row)
        out['timing_coverage'].append(take(row, SCHEMA['timing_coverage']))
    out['budgets'] = [take(r, SCHEMA['budgets']) for r in tables['settings']
                      if r['name'] in {'work_mem', 'hash_mem_multiplier', 'citus.max_adaptive_executor_pool_size',
                                       'citus.task_executor_type'}]
    out['workers'] = [take(r, SCHEMA['workers']) for r in tables['workers']]
    for t in tables['tasks']:
        row = take(t, SCHEMA['tasks'])
        row['execution_site'] = node_role(row['execution_site'])
        m = t.get('payload_measurement') or {}
        row.update(payload_bytes=measured(m), payload_status=m.get('availability', 'unavailable'))
        out['tasks'].append(row)
    out['task_distributions'] = [take(r, SCHEMA['task_distributions']) for r in tables['percentiles']
                                 if r['population'] == 'observed_tasks']
    statement_plans = {s['plan_id'] for s in tables['statements'] if s['layer'] != 'coordinator_stage'}
    out['intervals'] = interval_rows([r for r in tables['intervals'] if r['plan_id'] in statement_plans])
    out['nodes'], out['locations'], out['identity_scopes'] = location_tables(tables, out['local'])
    attach_node_references(tables, out)
    measures = {(r['operator_id'], r['metric']): r for r in tables['measurements']}
    for o in tables['operators']:
        if o['operator_type'] not in {'Hash Join', 'Merge Join', 'Nested Loop', 'Hash',
                                      'Aggregate', 'Sort', 'Incremental Sort', 'Materialize', 'Memoize', 'WindowAgg'}:
            continue
        p = o.get('properties') or {}
        row = take(o, SCHEMA['operations'])
        for col, prop in [('join_type', 'Join Type'), ('strategy', 'Strategy'),
                          ('sort_method', 'Sort Method'), ('peak_memory_kb', 'Peak Memory Usage'),
                          ('hash_batches', 'Hash Batches'), ('disk_usage_kb', 'Disk Usage')]:
            row[col] = p.get(prop)
        row['temp_written_blocks'] = measured(measures.get((o['operator_id'], 'Temp Written Blocks'), {}))
        out['operations'].append(row)
    return out


def dictionary():
    lines = ['# Physical Trace View: ugovor tabela', '',
             'Region je geografska ili logička infrastrukturna cjelina. Koordinator je čvor Citus klastera. '
             'Region može sadržavati više klastera i nije sinonim za koordinator.', '',
             'Kolone su fiksne i kada je tabela prazna. Prazno/null znači nepoznato ili neprimjenjivo, nikad nulu.',
             'Izvorni identiteti su iz TIR-a. node_uid i endpoint_uid su izvedene reference ovog izvoza. '
             'Čitljive oznake nalaze se u [mapi identiteta](../podaci/identities.csv).', '']
    for name, fields in SCHEMA.items():
        lines += [f'## {name}', '', '| Kolona | Jedinica/tip | Značenje |', '|---|---|---|']
        for f in fields:
            unit, meaning = EXTRA[f] if f in EXTRA else FIELDS[f]
            if name == 'flows' and f == 'bytes':
                meaning = 'Zbir bajtova samo unutar istih krajeva, naredbe, mehanizma, lokalnosti i semantike. Bez zajedničkog ukupnog mrežnog zbira.'
            lines.append(f'| `{f}` | {unit} | {meaning} |')
        lines.append('')
    return '\n'.join(lines)


def export(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('Output must not overlap TIR source')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output must be empty')
    tables, manifest = load(source)
    result = project(tables)
    output.mkdir(parents=True, exist_ok=True)
    overview, data, metadata = (output / name for name in ('pregled', 'podaci', 'meta'))
    for directory in (overview, data, metadata):
        directory.mkdir()
    (metadata / 'schema.json').write_text(json.dumps({name: {f: EXTRA[f] if f in EXTRA else FIELDS[f]
                                                        for f in fields} for name, fields in SCHEMA.items()}, indent=2)+'\n')
    (overview / 'COLUMNS.md').write_text(dictionary())
    for name, fields in SCHEMA.items():
        write_csv(data / f'{name}.csv', result[name], list(fields))
    (data / 'view.json').write_text(json.dumps({'schema': VIEW_SCHEMA, 'tables': result}, indent=2)+'\n')
    labels = {}
    for field, prefix, rows in [('path_id','F',tables['paths']), ('coordinator_id','C',tables['coordinators']),
                               ('plan_id','P',tables['statements']), ('group_id','G',tables['workers']),
                               ('clock_boot_id','D',tables['intervals']), ('task_id','T',tables['tasks']),
                               ('root_operator_id','O',tables['statements']), ('batch_id','B',result['batches'])]:
        for i, value in enumerate(sorted({r[field] for r in rows if r.get(field)}), 1):
            labels[value] = f'{prefix}{i}'
    for name, key, label in [('nodes', 'node_uid', 'node_ref'),
                             ('identity_scopes', 'identity_scope_id', 'scope_ref'),
                             ('endpoints', 'endpoint_uid', 'endpoint_ref')]:
        labels.update({r[key]: r[label] for r in result[name]})
    write_csv(data/'identities.csv', [{'label': v, 'source_id': k} for k,v in labels.items()], ['label','source_id'])
    page_dir = overview
    def friendly(rows):
        def fmt(k, v):
            if k == 'source_scope_id':
                return labels.get(v, 'izvor u CSV-u')
            if isinstance(v, str):
                return labels.get(v, v)
            if k in {'source', 'target'} and isinstance(v, dict):
                identity = ', '.join(labels[i] for i in v.get('node_uids', []))
                endpoint = labels.get(v.get('endpoint_uid'), '?')
                return identity if v.get('node_identity_status') == 'resolved' else f'{endpoint} (nerazriješeno)'
            if k == 'endpoint_evidence' and isinstance(v, dict):
                names = ', '.join(v.get('worker_ids') or []) or v.get('worker') or '?'
                return f"{v.get('role') or '?'}: {names}"
            if k in {'coordinator_ids', 'group_ids', 'endpoint_addresses', 'node_uids'} and isinstance(v, list):
                return ', '.join(labels.get(i, i) for i in v) or '?'
            if k == 'candidate_coordinator_ids' and isinstance(v, list):
                return [labels.get(i, i) for i in v]
            return v
        return [{k: (fmt(k, v) + ' (djelimično)' if k == 'node_uids' and row.get('node_identity_status') == 'partial' else
                     'globalno (GAC)' if k == 'region' and v is None and
                     (row.get('layer') == 'gac' or row.get('node_role') == 'gac' or
                      (row.get('endpoint_evidence') or {}).get('role') == 'gac') else fmt(k,v))
                 for k,v in row.items()} for row in rows]
    def section(name, title, cols, note, limit=None, rows=None):
        rows = result[name] if rows is None else rows
        visible = rows if limit is None else rows[:limit]
        body = f'## {title}\n\n{note}\n\n' + md_table(friendly(visible), cols)
        if not rows:
            body += '\n\nNema zapisa u ovom TIR-u. To nije dokaz odsustva aktivnosti.'
        if limit is not None and len(rows)>limit:
            body += f'\n\nPrikazano {limit} od {len(rows)} zapisa. Potpuna tabela je u CSV-u.'
        csv_link = os.path.relpath(data / f'{name}.csv', page_dir)
        definitions = os.path.relpath(overview / 'COLUMNS.md', page_dir)
        return body + f'\n\n[CSV: {name}]({csv_link}) | [Definicije]({definitions}#{name})\n\n'
    pages = {
      'LOCATIONS.md': section('nodes', 'Mapa opaženih čvorova',
          [('node_ref','Čvor'),('identity_scope_id','Opseg'),('region','Region'),('node_role','Uloga'),('node_name','Zapisano ime'),
           ('endpoint_addresses','Adrese / endpointi'),('coordinator_ids','Naredbe'),('group_ids','Grupe'),
           ('location_basis','Izvor lokacije')],
          'W je worker, K koordinator. S je izvršni opseg, ne dokaz zasebnog klastera. Adresa je opis, ne ključ. Isti server može imati više opsega kad trag ne potvrđuje zajednički klaster.')
         + section('identity_scopes', 'Identitetski opsezi',
          [('scope_ref','Opseg'),('region','Region'),('scope_kind','Vrsta'),('source_scope_id','Izvor'),('cluster_identity_status','Identitet klastera')],
          'Ne spajamo naredbe ili grupe prema regionu, imenu ili privatnoj IP adresi. Historijski TIR nema provjeren identitet klastera.')
         + section('locations', 'Plan → čvor → region',
          [('plan_id','Plan'),('node_ref','Čvor'),('region','Region'),('layer','Vrsta plana'),
           ('coordinator_id','Naredba'),('phase_id','Opseg'),('group_id','Grupa'),('attribution','Pripadnost')],
          'Svaki plan ima jednu lokacijsku referencu. Grupni rad ostaje grupni, čak i kad je region poznat.')
         + section('endpoints', 'Krajevi tokova',
          [('endpoint_ref','Kraj'),('flow_id','Tok'),('endpoint_side','Strana'),('region','Region'),
           ('node_uids','Čvorovi'),('node_identity_status','Identitet'),('endpoint_evidence','Opažena oznaka')],
          'E je opaženi kraj toka, ne potvrđen server. Veza s čvorom zahtijeva izvorni identitet izvršenja. IP ili ime nisu dovoljan dokaz. Izvorni opisi su u endpoints.csv.',40),
      'LOCAL.md': section('local','Lokalni GAC i koordinatorski opsezi',
         [('plan_id','Plan'),('region','Region'),('layer','Mjesto'),('coordinator_id','Naredba'),('root_type','Korijen'),('operator_types','Operatori'),
          ('output_rows','Izlazni redovi'),('temp_read_blocks','Temp read blk'),('temp_written_blocks','Temp write blk'),
          ('shared_read_blocks','Shared read blk'),('shared_hit_blocks','Shared hit blk'),('duration_ms','SQL ms')],
         'Jedan red po lokalnom planu. Korijen, interni opseg i lokalni task nisu sabirljivi dijelovi troška.',
         rows=[r for r in result['local'] if r['layer'] != 'worker'])
         + section('budgets','Snimljene postavke memorije i izvršavanja',
          [('plan_id','Plan'),('name','Postavka'),('setting','Snimljena vrijednost')],
          'Samo efektivne postavke iz ovog traga. Prazno ne znači podrazumijevani work_mem.')
         + section('operations','Operacije spajanja i materijalizacije',
          [('plan_id','Plan'),('operator_type','Operator'),('join_type','Join'),('strategy','Strategija'),('sort_method','Sort'),
           ('output_rows','Izlazni redovi'),('temp_written_blocks','Temp write blk'),('peak_memory_kb','Peak kB'),('hash_batches','Hash batches')],
          'Planski dokaz, ne flag pritiska. Temp operatora se ne dodaje temp-u korijena.',40),
      'STATEMENTS.md': section('local','Lokalni SQL opsezi na svim čvorovima',
          [('plan_id','Plan'),('region','Region'),('layer','Mjesto'),('node_uids','Čvor'),('coordinator_id','Naredba'),('phase_id','Opseg'),
           ('shared_read_blocks','Shared read blk'),('shared_hit_blocks','Shared hit blk'),('temp_read_blocks','Temp read blk'),
           ('temp_written_blocks','Temp write blk'),('duration_ms','SQL ms')],
          'Worker plan se otvara preko statements/plan identiteta. Brojači uključuju lokalno podstablo, nisu ekskluzivni CPU.',40),
      'WORKERS.md': section('workers','Worker po opsegu i vrsti ulaza',
         [('coordinator_id','Naredba'),('region','Region'),('phase_id','Opseg'),('group_id','Grupa'),('node_uids','Čvor'),('input_kind','Ulaz'),
          ('observed_task_count','Taskovi'),('base_rows','Osnovni redovi'),('base_rows_share','Udio'),
          ('intermediate_read_rows','Međurezultat redovi'),('temp_written_blocks','Temp write blk'),('temp_written_share','Temp udio')],
         'Isti worker može imati više redova. Osnovni skenovi i čitanje međurezultata ostaju odvojeni.')
         + section('groups','Pripadnost zajedničkog rada', [('group_id','Grupa'),('candidate_coordinator_ids','Kandidatske naredbe')],
          'Rad grupe nije zasebno pripisan svakom kandidatu.')
         + section('task_distributions','Raspodjela unutar task populacije',
          [('coordinator_id','Naredba'),('phase_id','Opseg'),('input_kind','Ulaz'),('metric','Mjera'),('unit','Jedinica'),
           ('known_n','Poznato'),('n','Opaženo'),('p50','p50'),('p95','p95'),('maximum','Max')],
          'Percentili jednog traga, ne SLO. Različiti izvori vremena ostaju zasebni redovi.'),
      'TASKS.md': section('tasks','Taskovi',
          [('task_id','Task'),('coordinator_id','Naredba'),('region','Region'),('phase_id','Opseg'),('node_uids','Čvor'),('execution_site','Mjesto'),
           ('payload_bytes','Payload B'),('base_rows','Osnovni redovi'),('temp_written_blocks','Temp write blk'),
           ('statement_duration_ms','SQL ms'),('measurement_binding','Pripadnost')],
          'Payload nije TCP. SQL trajanje nije cijeli task lifecycle. Svi taskovi su u CSV-u.',40),
      'FLOWS.md': section('flows','Tipizirani tokovi',
          [('flow_id','Tok'),('region','Region'),('coordinator_id','Naredba'),('input_name','Ulaz'),('kind','Vrsta'),('source','Izvor'),('target','Cilj'),
           ('locality','Lokalnost'),('record_count','Zapisi'),('known_bytes_count','Poznato'),('bytes','B'),('bytes_status','Status')],
          'Naredba ? ostaje nepripisana. B = ? znači da količina nije utvrđena, ne da prijenosa nema ili da je 0 B. '
          'Razlog je u koloni Status. Lokalni fragment nije mrežni promet. TCP tok, task payload i veličina datoteke nisu isti bajtovi.',40)
         + section('batches','Dohvati međurezultata',
          [('flow_id','Tok'),('batch_id','Batch'),('source_fragment_count','Fragmenti'),('bytes','B'),
           ('busy_span_ms','Fetch busy ms'),('timing_status','Vrijeme status')],
          'Ovo su zabilježeni dohvati međurezultata, ne pojedinačni FDW fetch pozivi iz početne tabele. Cijeli skup je u CSV-u.',20),
      'TIME.md': section('timing_coverage','Pokrivenost vremena',
          [('plan_id','Plan'),('region','Region'),('layer','Mjesto'),('node_uids','Čvor'),('coordinator_id','Naredba'),
           ('segment_count','Segmenti'),('segment_status','Intervali'),('duration_ms','SQL ms'),('timing_source','Izvor trajanja')],
          'Absent intervali ne poništavaju pojedinačno trajanje. Trajanja se ne sabiraju u wall-clock.',40)
         + section('intervals','Executor intervali',
          [('plan_id','Plan'),('call_index','Poziv'),('kind','Vrsta'),('start_offset_ms','Start ms'),('end_offset_ms','End ms'),
           ('segment_duration_ms','Trajanje ms'),('clock_boot_id','Boot'),('complete','Potpuno'),('status','Status')],
          'Svaki plan počinje od vlastitog prvog opaženog segmenta. To nisu poravnati hostovi. Sirove granice i clock identiteti ostaju u CSV-u.',40),
    }
    for name, body in pages.items():
        (overview/name).write_text('[Početni pregled](../README.md) | [Mapa izvršenja](LOCATIONS.md)\n\n'+body)
    page_dir = output
    main = '# Trace View: fizičko izvršenje\n\n'
    main += ('[Mapa izvršenja](pregled/LOCATIONS.md) | [Lokalna obrada](pregled/LOCAL.md) | [Workeri](pregled/WORKERS.md) | [Taskovi](pregled/TASKS.md) | [SQL opsezi](pregled/STATEMENTS.md) | '
             '[Tokovi i batchevi](pregled/FLOWS.md) | [Vrijeme](pregled/TIME.md) | [Rječnik](pregled/COLUMNS.md)\n\n'
             'Fiksne tabele, bez dijagnostičkih rečenica. `?` je nepoznato/neprimjenjivo, `0` poznata nula. '
             'Redovi su izlasci operatora uz petlje, ne jedinstveni redovi ili CPU rad.\n\n'
             'Region označava infrastrukturnu cjelinu. Nazivi tokova označavaju konkretne čvorove: '
             '`worker_to_coordinator`, `coordinator_to_gac`.\n\n'
             '[Identiteti](podaci/identities.csv) | [Mašinski pogled](podaci/view.json)\n\n'
             '`pregled/` sadrži čitljive tabele, `podaci/` potpune CSV/JSON podatke, '
             'a `meta/` shemu i kontrolne sume.\n\n')
    main += section('fdw','FDW putanje', [('path_id','Putanja'),('region','Region'),('coordinator_id','Naredba'),
        ('fdw_emitted_rows','FDW redovi'),('fdw_bytes','FDW B'),('fetch_batches','Fetch pozivi'),('fetch_size','Fetch size'),
        ('rescan_count','Rescan'),('fetch_coverage','FDW dohvat'),('worker_base_rows','Osnovni worker redovi'),
        ('worker_to_output_ratio','W/izlaz')],
        '`complete` u koloni FDW dohvat odnosi se samo na pokrivenost FDW dohvata, ne svih taskova, planova i tokova putanje. '
        'Fetch pozivi su brojač, ne broj pojedinačno vremenski izmjerenih FDW batcheva. '
        'Naredbe se prate referencom. Grupni worker rad se ne kopira u svaku putanju.')
    main += section('commands','Koordinatorske naredbe i task opseg',
        [('coordinator_id','Naredba'),('plan_id','Plan'),('region','Region'),('planned_task_count','Planirani taskovi'),
         ('captured_task_count','Opaženi direktni'),('remote_task_count','Udaljeni direktni'),
         ('observed_worker_count','Workeri'),('task_plan_coverage','Task pokrivenost'),('role_status','Plan uloga')],
        'Direktni taskovi nisu svi interni poslovi. Jedna naredba se prikazuje jednom, i kad joj pripada više FDW grana.')
    main += section('workers','Raspodjela rada i temp upisa',
        [('coordinator_id','Naredba'),('region','Region'),('phase_id','Opseg'),('group_id','Grupa'),('node_uids','Čvor'),('input_kind','Ulaz'),
         ('base_rows','Osnovni redovi'),('base_rows_share','Udio'),('intermediate_read_rows','Međurezultat redovi'),
         ('temp_written_blocks','Temp write blk'),('temp_written_share','Temp udio')],
        'Ne spajamo različite opsege u jedan regionalni broj.',12)
    main += section('local','Lokalna obrada GAC-a i koordinatora',
        [('plan_id','Plan'),('region','Region'),('layer','Mjesto'),('coordinator_id','Naredba'),('root_type','Korijen'),
         ('output_rows','Izlazni redovi'),('shared_read_share','Read udio'),('temp_written_blocks','Temp write blk'),
         ('duration_ms','SQL ms'),('segment_status','Intervali')],
        'Korijen i interni koordinatorski plan ostaju odvojeni. Operatori, brojači i izvori vremena su u Lokalna obrada.',
        rows=[r for r in result['local'] if r['layer'] != 'worker'])
    main += section('flows','Kretanje rezultata i međurezultata',
        [('flow_id','Tok'),('coordinator_id','Naredba'),('input_name','Ulaz'),('kind','Vrsta'),('source','Izvor'),('target','Cilj'),
         ('locality','Lokalnost'),('record_count','Zapisi'),('bytes','B'),('bytes_status','Status')],
        'B = ? znači da količina nije utvrđena, ne da prijenosa nema ili da je 0 B. Razlog je u koloni Status. '
        'Nepripisani tokovi su vidljivi. Dohvati međurezultata i njihova trajanja su u Tokovi i batchevi.',12)
    main += '\n[TIR izvor]('+os.path.relpath(source/'README.md',output)+')\n'
    (output/'README.md').write_text(main)
    # Recheck inputs after exporting. Never silently mutate or enrich retained evidence.
    for name, digest in manifest['sha256'].items():
        if sha(source/name) != digest:
            raise ValueError(f'Source changed during export: {name}')
    files = sorted(p for p in output.rglob('*') if p.is_file())
    (metadata/'manifest.json').write_text(json.dumps({'source_tir':str(source), 'source_manifest_sha256':sha(source/'manifest.json'),
        'schema':VIEW_SCHEMA,'new_sql_executed':False,
        'checksum_base':'..',
        'sha256':{str(p.relative_to(output)):sha(p) for p in files}},indent=2)+'\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = export(args.source,args.output)
    print(json.dumps({k:len(v) for k,v in result.items()},indent=2))


if __name__ == '__main__':
    main()
