"""Materialize one deterministic SF=1 population on the oracle and its disjoint thirds."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import re
import tarfile
from common import *
from heartbeat import heartbeat

INDEX = {'region':[('r_regionkey',)], 'nation':[('n_nationkey',)], 'part':[('p_partkey',)],
         'supplier':[('s_suppkey',)], 'partsupp':[('ps_partkey','ps_suppkey'),('ps_suppkey',)],
         'customer':[('c_custkey',)], 'orders':[('o_orderkey',),('o_custkey',)],
         'lineitem':[('l_orderkey','l_linenumber'),('l_partkey','l_suppkey'),('l_suppkey',)]}
DDL = {t.lower(): cols for t,cols in re.findall(r'CREATE TABLE\s+(\w+)\s*\((.*?)\)\s*;', (SOURCE/'dss.ddl').read_text(),re.I|re.S)}
COUNTS = dict(region=5,nation=25,part=200000,supplier=10000,partsupp=800000,customer=150000,orders=1500000,lineitem=6001215)

def owned_schema(n,schema):
    existing=sql(n,f"SELECT coalesce(obj_description(oid,'pg_namespace'),'unmarked') FROM pg_namespace WHERE nspname='{schema}'")
    if existing==OWNER: return
    if existing: raise RuntimeError(f'Unowned schema {n} {schema}')
    sql(n,f"BEGIN; CREATE SCHEMA {schema}; COMMENT ON SCHEMA {schema} IS '{OWNER}'; COMMIT;")


def prepare_data(node, tar, manifest):
    cmd=f"""set -eu
if [ ! -d {STAGE} ]; then mkdir -m 755 {STAGE}; echo {OWNER} > {STAGE}/OWNER; fi
test "$(cat {STAGE}/OWNER)" = {OWNER}
cd {STAGE}
tar -xf -
if ! sha256sum -c tables.sha256 --status 2>/dev/null; then
  mkdir -p build
  DSS_CONFIG="$PWD" DSS_PATH="$PWD/build" ./dbgen -f -s 1 > dbgen.log 2>&1
  (cd build; sha256sum -c ../tables.sha256 --status)
  mv build/*.tbl .
fi
sha256sum -c tables.sha256 --status"""
    remote(node,cmd,tar,timeout=300)
    mark('data-'+node,{'source_sha256':manifest})


def audit_table(node, schema, table):
    key=KEY[table]
    return json.loads(sql(node,f"SELECT json_build_array(count(*),min({key}),max({key}),coalesce(sum(hashtextextended(t::text,0)::numeric),0)::text) FROM {schema}.{table} t"))


def load_node(node, tar, manifest):
    schema=ORACLE if node==GAC else TAG
    prepare_data(node,tar,manifest)
    owned_schema(node,schema)
    stats={}
    for t, (a,b) in CUT.items():
        present=sql(node,f"SELECT to_regclass('{schema}.{t}') IS NOT NULL")=='t'
        if not present:
            cond='1' if node==GAC else [f'$1<{a}',f'$1>={a} && $1<{b}',f'$1>={b}'][COORDS.index(node)]
            awk=f"""awk -F'|' '{cond} {{sub(/[|]$/,""); print}}' {STAGE}/{t}.tbl"""
            stmt=['BEGIN',f'CREATE TABLE {schema}.{t} ({DDL[t]})']
            if node!=GAC:
                coloc={'lineitem':'orders','partsupp':'part'}.get(t)
                coloc=(schema+'.'+coloc) if coloc else 'none'
                stmt+=['SET LOCAL citus.shard_count=16',f"SELECT create_distributed_table('{schema}.{t}','{KEY[t]}',colocate_with=>'{coloc}')"]
            stmt += [f"""COPY {schema}.{t} FROM PROGRAM '{awk.replace(chr(39),chr(39)*2)}' WITH(FORMAT CSV, DELIMITER '|', QUOTE E'\\x01')"""]
            for j,cols in enumerate(INDEX[t]):
                cols=','.join(cols)
                stmt += [f'CREATE {"UNIQUE " if j==0 else ""}INDEX ON {schema}.{t} ({cols})']
            stmt += [f'ANALYZE {schema}.{t}', 'COMMIT']
            sql(node,';\n'.join(stmt)+';',timeout=750)
        stats[t]=audit_table(node,schema,t)
        mark('load-'+node,{'completed_tables':stats})
        print(node,t,stats[t][0],flush=True)
    return node,stats


def federation():
    owned_schema(GAC,FED)
    for table,(a,b) in CUT.items():
        if sql(GAC,f"SELECT to_regclass('{FED}.{table}') IS NOT NULL")=='t': continue
        stmt=['BEGIN', f'CREATE TABLE {FED}.{table} ({DDL[table]}) PARTITION BY RANGE ({KEY[table]})']
        bounds=[('MINVALUE',a),(a,b),(b,'MAXVALUE')]
        for region,(lo,hi) in zip(REGIONS,bounds):
            stmt.append(f"""CREATE FOREIGN TABLE {FED}.{table}_{region} PARTITION OF {FED}.{table} FOR VALUES FROM ({lo}) TO ({hi}) SERVER {region}_citus OPTIONS (schema_name '{TAG}',table_name '{table}',fetch_size '10000')""")
        stmt += [f'ANALYZE {FED}.{table}', 'COMMIT']
        sql(GAC,';\n'.join(stmt)+';',timeout=900)
        mark('federation-'+table,{'table':table,'partitions':3})
        print('GAC FDW',table,flush=True)


def load():
    assert_lock()
    assert (D/'checkpoint/initial.json').exists()
    for name in ('dbgen','dists.dss'): assert (SOURCE/name).is_file()
    manifest={p.name:sha(p) for p in sorted((D/'tables').glob('*.tbl'))}
    assert len(manifest)==8
    write(D/'source-tables.json',manifest)
    sums=''.join(f'{v}  {k}\n' for k,v in manifest.items()).encode()
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w') as tf:
        for name in ('dbgen','dists.dss'): tf.add(SOURCE/name,arcname=name)
        info=tarfile.TarInfo('tables.sha256');info.size=len(sums);tf.addfile(info,io.BytesIO(sums))
    mark('load-intent',{'remote_path':STAGE,'owner':OWNER,'schemas':{GAC:[ORACLE,FED],**{n:[TAG] for n in COORDS}},'cleanup':'cleanup.py'})
    with heartbeat(D) as status,ThreadPoolExecutor(max_workers=4) as ex:
        status(operation='generate_load_validate',nodes=[GAC,*COORDS])
        futures=[ex.submit(load_node,n,buf.getvalue(),manifest) for n in (GAC,*COORDS)]
        stats=dict(f.result() for f in as_completed(futures))
        for table,(a,b) in CUT.items():
            rows=[stats[n][table] for n in COORDS]
            ref=stats[GAC][table]
            assert sum(x[0] for x in rows)==ref[0]==COUNTS[table]
            assert sum(int(x[3]) for x in rows)==int(ref[3])
            assert rows[0][2]<a<=rows[1][1]<=rows[1][2]<b<=rows[2][1]
        write(D/'population.json',stats)
        status(operation='create_foreign_partitions',node=GAC)
        federation()
        mark('loaded',{'population_sha256':sha(D/'population.json'),'global_rows':sum(COUNTS.values())})

if __name__=='__main__': load()
