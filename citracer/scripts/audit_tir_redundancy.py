"""Read-only audit of TIR repetition, JSON encoding and projection consistency."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path


KEYS = {
    'entities': ('graph', 'id'), 'relations': ('graph', 'id'),
    'operators': ('operator_id',), 'statements': ('plan_id',),
    'paths': ('path_id',), 'tasks': ('task_id',), 'transfers': ('boundary_id',),
    'measurements': ('operator_id', 'category', 'metric'),
}
DEFINITION = ('metric', 'category', 'unit', 'sources', 'measurement_kind',
              'metric_definition_id', 'formula_version', 'scope_semantics', 'aggregation_law')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit_tables(tables):
    duplicates = {}
    json_columns = []
    bad_json = []
    double_encoded = []
    for name, rows in tables.items():
        for r in rows:
            for field in ('attributes', 'properties', 'provenance', 'measurements',
                          'payload_measurement', 'fdw_bytes_measurement'):
                value=r.get(field) or ''
                if value.startswith('"'):
                    try:
                        decoded=json.loads(value)
                        if isinstance(decoded,str) and isinstance(json.loads(decoded),(dict,list)):
                            double_encoded.append({'table':name,'field':field})
                    except (ValueError,TypeError):
                        pass
        if name in KEYS:
            counts = Counter(tuple(r.get(k) for k in KEYS[name]) for r in rows)
            duplicates[name] = sum(n-1 for n in counts.values() if n>1)
        for field in sorted({k for r in rows for k in r}):
            counts = Counter(r[field] for r in rows if r.get(field) and r[field][0] in '[{')
            if not counts:
                continue
            for value in counts:
                try:
                    json.loads(value)
                except ValueError:
                    bad_json.append({'table': name, 'field': field})
            json_columns.append({'column':f'{name}.{field}', 'cells':sum(counts.values()),
                                 'distinct_values':len(counts),
                                 'content_bytes':sum(len(s.encode())*n for s,n in counts.items()),
                                 'repeated_content_bytes':sum(len(s.encode())*(n-1) for s,n in counts.items())})
    mismatches = []
    verified = Counter()
    entities = {(r['graph'],r['id']):json.loads(r['attributes']) for r in tables.get('entities',[])}
    for r in tables.get('operators',[]):
        properties=json.loads(r['properties'])
        original=entities.get(('operator_execution_graph',r['operator_id']),{}).get('properties')
        if properties==original:
            verified['operator_properties_duplicated_in_entities']+=1
        else:
            mismatches.append({'type':'operator_properties','id':r['operator_id']})
    for r in tables.get('transfers',[]):
        p=json.loads(r['provenance'])
        for field, key in [('measurements','dimensions'),('source','source'),('target','target')]:
            if json.loads(r[field])==p.get(key):
                verified[f'transfer_{field}_duplicated_in_provenance']+=1
            else:
                mismatches.append({'type':f'transfer_{field}','id':r['boundary_id']})
    statements={r['plan_id']:r for r in tables.get('statements',[])}
    for name in ['gac','coordinators']:
        for r in tables.get(name,[]):
            # Coordinators add a self-reference absent in the generic statement row.
            fields=set(r)&set(statements.get(r['plan_id'],{})) - {'coordinator_id'}
            if fields and all(r[k]==statements[r['plan_id']][k] for k in fields):
                verified[f'{name}_statement_projection']+=1
            else:
                mismatches.append({'type':f'{name}_statement_projection','id':r['plan_id']})
    measurements=tables.get('measurements',[])
    definitions=Counter(tuple(r.get(k) for k in DEFINITION) for r in measurements)
    statuses=Counter((r.get('availability'),r.get('value')=='') for r in measurements)
    return {'duplicate_keys':duplicates, 'invalid_json':bad_json, 'double_encoded_json':double_encoded,
            'projection_mismatches':mismatches,
            'verified_redundancy':dict(verified), 'measurement_rows':len(measurements),
            'measurement_definition_variants':len(definitions),
            'measurement_statuses':[{'availability':k[0],'empty_value':k[1],'rows':v} for k,v in statuses.items()],
            'json_columns':sorted(json_columns,key=lambda r:-r['content_bytes'])}


def audit(source):
    manifest=json.loads((source/'manifest.json').read_text())
    for name,expected in manifest['sha256'].items():
        if digest(source/name)!=expected:
            raise ValueError(f'Input checksum mismatch: {source/name}')
    tables={}
    sizes={}
    for path in sorted(source.glob('*.csv')):
        with path.open(newline='',encoding='utf-8') as stream:
            tables[path.stem]=list(csv.DictReader(stream))
        sizes[path.name]=path.stat().st_size
    return {'source':str(source),'manifest_sha256':digest(source/'manifest.json'),
            'csv_bytes':sum(sizes.values()),'csv_sizes':sizes,**audit_tables(tables)}


def main():
    generated=Path(__file__).resolve().parents[2]/'local/trace-analysis'
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sources', type=Path, nargs='+', help='TIR directories with manifests')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise ValueError('Output must be empty')
    sources=args.sources
    results=[audit(p) for p in sources]
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'audit.json').write_text(json.dumps(results,indent=2,ensure_ascii=False)+'\n')
    lines=['# Audit ponavljanja u TIR-u','',
           'Odabrani izvori. Read-only pregled, bez novog SQL-a i bez promjene podataka.', '',
           '| Izvor | CSV MB | Mjerni redovi | Varijante definicije | Duplirani ključevi | Neslaganja kopija |',
           '|---|---:|---:|---:|---:|---:|']
    for r in results:
        source=Path(r['source']); label=source.parent.name+' (noviji trag)' if source.name=='tir' else source.name
        mb=f"{r['csv_bytes']/1e6:.2f}".replace('.',',')
        lines.append(f"| {label} | {mb} | {r['measurement_rows']} | {r['measurement_definition_variants']} | {sum(r['duplicate_keys'].values())} | {len(r['projection_mismatches'])} |")
    lines += ['', 'MB je 1.000.000 bajtova. Varijanta definicije uključuje ime mjere, jedinicu, izvore, verziju i pravilo sabiranja.',
              'JSON sadržaj broji se nakon CSV dekodiranja. Ponavljanje sadržaja nije procjena konačne uštede na disku.',
              'Statusi nedostupnih mjerenja nisu nule i nisu označeni kao suvišni samo zato što nemaju vrijednost.',
              '', '[Detaljni rezultati](audit.json)', '']
    (args.output/'README.md').write_text('\n'.join(lines),encoding='utf-8')
    (args.output/'manifest.json').write_text(json.dumps({'new_sql_executed':False,
        'script_sha256':digest(Path(__file__)), 'sha256':{p.name:digest(p) for p in sorted(args.output.iterdir()) if p.is_file()}},indent=2)+'\n')
    print('\n'.join(lines))


if __name__=='__main__':
    main()
