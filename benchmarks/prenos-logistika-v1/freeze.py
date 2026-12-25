"""Reconstruct reference parameters exclusively from historical campaigns."""
import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median, pvariance

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('archive', type=Path)
parser.add_argument('captures', type=Path)
parser.add_argument('output', type=Path)
args = parser.parse_args()
arch = args.archive
h1 = arch / 'h1-path-transfer-v1/provenance.jsonl.gz'
labels = arch / 'path-features-freeze-v2/physical_annotations.csv'
assign = arch / 'path-clustering-v2/assignments.csv'
model = arch / 'path-clustering-v2/model.json'
sources = {str(p.relative_to(arch)):hashlib.sha256(p.read_bytes()).hexdigest()
           for p in (h1, labels, assign, model)}
sources['captures.jsonl'] = hashlib.sha256(args.captures.read_bytes()).hexdigest()
durations = {}
for line in args.captures.read_text().splitlines():
    row = json.loads(line)
    if row['group'] == 'physical':
        durations[row['state'], int(row['rep'])] = row['metrics']['duration']
training = defaultdict(list)
with gzip.open(h1, 'rt') as stream:
    for line in stream:
        row = json.loads(line)
        meta = row['record']
        if meta['volume'] != 1000000 or meta['arm'] not in ('regional','gac_high'):
            continue
        entry = row['candidates']['worker_base_scan_emissions_per_regional_root_emission']
        w = entry['absolute']
        r = entry['operands']['regional_root_emissions']['value']
        ms = durations[meta['state_id'][3:],int(meta['capture_id'].split(':')[-1])]
        training[meta['state_id'],meta['region'],meta['reduction']].append([w,r,w/r,ms])
assert len(training) == 16 and all(len(x)==3 for x in training.values())
refs = {}
for name, cols in {'W':[0],'R':[1],'DRF':[2],'W_R':[0,1],'duration_ms':[3]}.items():
    xs = [(key[-1],[math.log1p(median(r[i] for r in rows)) for i in cols])
          for key,rows in training.items()]
    mu = [mean(col) for col in zip(*(x for _,x in xs))]
    sd = [math.sqrt(pvariance(col)) if pvariance(col)>1e-12 else 1
          for col in zip(*(x for _,x in xs))]
    centers = {}
    for label in sorted({k for k,_ in xs}):
        center = [median(col) for col in zip(*(x for k,x in xs if k==label))]
        centers[label] = [(v-m)/s for v,m,s in zip(center,mu,sd)]
    refs[name] = dict(mean=mu,scale=sd,centers=centers)
with labels.open() as f:
    annotations = {(r['state_id'],r['match_key']):r for r in csv.DictReader(f)}
assert len(annotations)==936
targets = list(next(iter(annotations.values())))[3:]
counts = Counter(s for s,_ in annotations)
def rates(keys):
    result = {}
    for target in targets:
        valid = [k for k in keys if annotations[k][target] in ('0','1')]
        result[target] = (sum(int(annotations[k][target])/counts[k[0]] for k in valid)
                          / sum(1/counts[k[0]] for k in valid)) if valid else None
    return result
clusters = defaultdict(list)
with assign.open() as f:
    for row in csv.DictReader(f):
        clusters[row['algorithm'],int(row['cluster'])].append((row['state_id'],row['match_key']))
decoder = {}
baseline = rates(annotations)
for algo in ('fcm','kmeans'):
    assert Counter(k for i in range(5) for k in clusters[algo,i]) == Counter(annotations.keys())
    decoder[algo] = []
    for i in range(5):
        d = rates(clusters[algo,i])
        decoder[algo].append({t:baseline[t] if v is None else v for t,v in d.items()})
result = dict(sources=sources,h1=refs,h2_model=json.loads(model.read_text()),
              h2_decoder=decoder,h2_baseline=baseline)
args.output.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
