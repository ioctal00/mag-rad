"""Render SQL, a blocked schedule and a lock file. No database connection."""
import argparse
import hashlib
import itertools
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output', type=Path)
args = parser.parse_args()
out = args.output
out.mkdir(parents=True, exist_ok=False)
queries = sorted((HERE / 'pitanja').glob('q*.sql'))
assert [p.stem for p in queries] == [f'q{i:02d}' for i in range(1, 13)]
views = ['BEGIN;', 'SET LOCAL search_path = freight_v1, public;']
foreign = ['BEGIN;', 'CREATE SCHEMA freight_eu;', 'CREATE SCHEMA freight_us;']
cases = []
checks = []
for index, path in enumerate(queries, 1):
    q = path.stem
    views.append(f'CREATE VIEW {q}_detail AS\n{path.read_text().rstrip()};')
    arms = ['detail', 'partial'] if index <= 6 else ['detail']
    if 'partial' in arms:
        views.append(f'CREATE VIEW {q}_partial AS SELECT k, sum(v)::bigint AS v '
                     f'FROM {q}_detail GROUP BY k;')
    for arm in arms:
        name = f'{q}_{arm}'
        for region in ('eu', 'us'):
            foreign.append(f'CREATE FOREIGN TABLE freight_{region}.{name} (k integer, v bigint) '
                           f'SERVER :"server_{region}" OPTIONS '
                           f"(schema_name 'freight_v1', table_name '{name}', fetch_size '1000');")
        # MATERIALIZED keeps the final group operation on the GAC in both arms.
        sql = (f'WITH incoming AS MATERIALIZED (\n'
               f'    SELECT k, v FROM freight_eu.{name}\n    UNION ALL\n'
               f'    SELECT k, v FROM freight_us.{name}\n)\n'
               'SELECT k, sum(v) AS total FROM incoming GROUP BY k ORDER BY k;\n')
        (out / f'{name}.sql').write_text(sql)
        cases.append(name)
    if index <= 6:
        # Symmetric multiset difference over complete results (not just row counts).
        a = (out / f'{q}_detail.sql').read_text().strip().rstrip(';')
        b = (out / f'{q}_partial.sql').read_text().strip().rstrip(';')
        checks.append(f"SELECT '{q}' AS question, count(*) AS differences FROM "
                      f'((({a}) EXCEPT ALL ({b})) UNION ALL (({b}) EXCEPT ALL ({a}))) diff;')
(out / 'views.sql').write_text('\n\n'.join(views + ['COMMIT;']) + '\n')
(out / 'foreign.sql').write_text('\n'.join(foreign + ['COMMIT;']) + '\n')
(out / 'equivalence.sql').write_text('\n'.join(checks) + '\n')
rng = random.Random(20261122)
blocks = list(itertools.product((125000, 2000000), ('1MB', '64MB')))
rng.shuffle(blocks)
steps = []
for volume, memory in blocks:
    for rep in range(4):
        ordered = cases.copy()
        rng.shuffle(ordered)
        for name in ordered:
            sqlfile = f'{name}.sql'
            steps.append(dict(id=f'n{volume}-{memory}-{name}-r{rep}', n=volume, memory=memory,
                              target_id='gac', sql=sqlfile, rep=rep, warmup=rep == 0,
                              sql_sha256=hashlib.sha256((out / sqlfile).read_bytes()).hexdigest()))
(out / 'plan.json').write_text(json.dumps(dict(seed=20261122,steps=steps),indent=2)+'\n')
files = [p for p in out.iterdir() if p.is_file()]
files += [HERE / n for n in ('regional.sql','prepare.py','README.md','frozen.json','freeze.py','score.py','oracle.py','ocekivani-odgovori.csv')] + queries
base = HERE.parent.parent
with (out / 'LOCK.json').open('w') as lock:
    json.dump({'generated': {p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in sorted(files) if p.parent == out},
               'sources': {str(p.relative_to(base)):hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in sorted(files) if p.parent != out}},lock,indent=2)
