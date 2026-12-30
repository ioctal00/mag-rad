"""Iz malih tabela obnovi parove, ocjene i dopunsku analizu osjetljivosti."""
import csv
import hashlib
import importlib.util
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PRIMARY = ROOT / 'dokazi/09-tpch-prenos'
NETWORK = ROOT / 'dokazi/10-tpch-mreza'


def rows(path):
    with path.open(newline='') as f:
        return list(csv.DictReader(f))


def load(path):
    return json.loads(path.read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    for line in (HERE / 'SHA256SUMS').read_text().splitlines():
        expected, name = line.split('  ', 1)
        assert digest(HERE / name) == expected, name
    source = importlib.util.spec_from_file_location('primary', PRIMARY / 'provjeri.py')
    verifier = importlib.util.module_from_spec(source)
    source.loader.exec_module(verifier)
    schedule = {s['id']: s for s in load(HERE / 'schedule.json')}
    original = {s['q']: s['sha256'] for s in load(PRIMARY / 'schedule.json') if s['phase'] == 'main'}
    oracle = {s['question']: s for s in load(PRIMARY / 'oracle.json') if s['phase'] == 'main'}
    runs = rows(HERE / 'izvrsenja.csv')
    assert len(runs) == len(schedule) == len({r['run_id'] for r in runs}) == 23
    assert {r['step'] for r in runs} == set(schedule)
    for r in runs:
        q = int(r['q'])
        expected_sql = original[q] if r['variant'] == 'izvorni' else digest(HERE / f'q{q}.sql')
        assert r['sql_sha256'] == schedule[r['step']]['sha256'] == expected_sql
        assert r['reference_sha256'] == oracle[q]['result_sha256']
        if r['sql_status'] == 'complete':
            assert r['result_sha256'] == r['reference_sha256']
            assert int(r['returned_rows']) == oracle[q]['result_row_count']
        else:
            assert r['sql_status'] == 'timed_out' and r['accepted'] == 'False'
            assert not r['result_sha256'] and not r['returned_rows']
    good = {r['run_id'] for r in runs if r['accepted'] == 'True'}
    groups = defaultdict(list)
    for row in rows(HERE / 'putanje.csv'):
        assert row['run_id'] in good
        groups[row['variant'], int(row['question']), row['identity']].append(row)
    pairs = rows(HERE / 'parovi.csv')
    assert len(groups) == len(pairs)
    samples = defaultdict(lambda: defaultdict(list))
    for pair in pairs:
        variant, q, identity = pair['variant'], int(pair['q']), pair['identity']
        records = groups[variant, q, identity]
        reasons = {s for r in records for s in r['exclusion'].split('|') if s}
        if Counter(int(r['rep']) for r in records) != {1: 1, 2: 1}:
            reasons.add('unpaired_or_ambiguous')
        signatures = {tuple(int(r[t] == 'True') for t in verifier.TARGETS) for r in records}
        if len(signatures) != 1:
            reasons.add('labels_changed')
        assert (not reasons) == (pair['accepted'] == 'True')
        assert '|'.join(sorted(reasons)) == pair['reason']
        if not reasons:
            samples[variant][q].append((np.median([verifier.profile(r) for r in records], axis=0), signatures.pop()))
    stored = {(r['variant'],int(r['q']),r['model'],int(r['seed'])): float(r['MSE']) for r in rows(HERE/'mse.csv')}
    models = load(PRIMARY/'modeli.json')
    computed = {(v,*key):score[0] for v, sample in samples.items() for key,score in verifier.score(models, sample).items()}
    assert stored.keys() == computed.keys()
    assert all(np.isclose(v, stored[key], atol=1e-12, rtol=0) for key,v in computed.items())
    reference = defaultdict(list)
    for r in rows(PRIMARY/'mse.csv') + rows(NETWORK/'spori-mse.csv'):
        reference[int(r['question']),r['model']].append(float(r['MSE']))
    before = {q for q,_ in reference}
    for (variant,q,model,_),score in computed.items():
        if variant == 'izvorni' and q not in before:
            reference[q,model].append(score)
    qs = sorted({q for q,_ in reference})
    assert all(len(s) == 5 for s in reference.values())
    natural,balanced = [np.array([mean(reference[q,m]) for q in qs]) for m in ('prirodni','balansirani')]
    diff = balanced-natural
    ix = np.random.default_rng(2026).integers(0,len(qs),size=(2000,len(qs)))
    print(len(runs),'izvršenja, nova izvorna pitanja:',sorted(set(qs)-before))
    print('MSE prirodni, balansirani, razlika:',natural.mean(),balanced.mean(),diff.mean())
    print('95% interval:',np.percentile(diff[ix].mean(1),[2.5,97.5]))
    assert load(HERE/'obnova.json')['restored']['matching_configuration']


if __name__ == '__main__':
    main()
