"""Score one state/region (median coordinates of three captures) per JSONL row."""
import json
import math
import sys
from pathlib import Path

F = json.loads(Path(__file__).with_name('frozen.json').read_text())

def scale(x, params):
    return [(math.log1p(v)-m)/s for v,m,s in zip(x,params['mean'],params['scale'],strict=True)]

def score(row):
    result = {'id':row['id'], 'h1':{}, 'h2':None}
    h = row.get('h1', {})
    for rep, cols in {'W':['W'],'R':['R'],'DRF':['DRF'],'W_R':['W','R'],
                      'duration_ms':['duration_ms']}.items():
        values = [h.get(c) for c in cols]
        if any(v is None for v in values):
            result['h1'][rep] = 'unavailable'
            continue
        params = F['h1'][rep]
        z = scale(values,params)
        ds = sorted((math.dist(z,c),k) for k,c in params['centers'].items())
        result['h1'][rep] = ('unresolved' if math.isclose(ds[0][0],ds[1][0],
                             rel_tol=1e-12,abs_tol=1e-12) else ds[0][1])
    model = F['h2_model']
    values = [row.get('h2',{}).get(c) for c in model['columns']]
    if any(v is None for v in values):
        return result
    z = scale(values,model['scaler'])
    preds = {'baseline':F['h2_baseline']}
    mae = {}
    for algo in ('fcm','kmeans'):
        centers = model['algorithms'][algo]['centers']
        d = [math.dist(z,c)**2 for c in centers]
        best = min(range(len(d)),key=d.__getitem__)
        rates = F['h2_decoder'][algo]
        hard = 'dominant_fcm' if algo=='fcm' else 'kmeans'
        preds[hard] = rates[best]
        mae[hard] = sum(abs(x-y) for x,y in zip(z,centers[best]))/len(z)
        if algo=='fcm':
            w = [1/max(s,1e-12) for s in d]
            u = [s/sum(w) for s in w]
            preds[algo] = {t:sum(p*r[t] for p,r in zip(u,rates)) for t in rates[0]}
            mix = [sum(p*v for p,v in zip(u,axis)) for axis in zip(*centers)]
            mae[algo] = sum(abs(x-y) for x,y in zip(z,mix))/len(z)
    result['h2'] = dict(probabilities=preds,coordinate_mae=mae)
    return result

if __name__ == '__main__':
    for line in sys.stdin:
        print(json.dumps(score(json.loads(line)), allow_nan=False))
