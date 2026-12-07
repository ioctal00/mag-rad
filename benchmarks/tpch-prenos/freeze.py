import numpy as np
from common import *
sys.path.insert(0,str(ROOT/'dokazi/08-revizija'))
from h2 import razvojni_podaci, core, PODUZORCI
x,y,_=razvojni_podaci()
assert x.shape==(1180,8)
neg,pos=(np.flatnonzero(y[:,3]==v) for v in (0,1)); n=min(len(neg),len(pos))
assert n==217
models=[]
for seed in PODUZORCI:
    rng=np.random.default_rng([seed,1])
    samples={'balansirani':np.sort(np.concatenate([rng.choice(a,n,replace=False) for a in (neg,pos)])), 'prirodni':np.sort(np.random.default_rng([seed,0]).choice(len(y),2*n,replace=False))}
    for name,ix in samples.items():
        sc=core.FrozenScaler('zscore').fit(x[ix]); z=sc.transform(x[ix]); c,_=core.fit_kmeans(z,6); q,_=core.fit_prototype_profiles(z,y[ix],c,method_family='km')
        models.append(dict(uzorak=name,seed=seed,ix_sha=hashlib.sha256(ix.astype('<i8').tobytes()).hexdigest(),center=sc.center_.tolist(),scale=sc.scale_.tolist(),centers=c.tolist(),Q=q.tolist()))
write(D/'modeli.json',models)
files=[D/'schedule.json',D/'modeli.json',HERE/'PROTOKOL.md',HERE/'render.py',HERE/'load.py',HERE/'common.py',Path(__file__),ROOT/'dokazi/08-revizija/h3_balansiranje.py',ROOT/'dokazi/08-revizija/h2.py',Path(core.__file__),core.INV/'build_inventory.py',core.INV/'path_inventory.csv',core.INV/'execution_inventory.csv',SOURCE/'dbgen',SOURCE/'qgen',D/'source-tables.json',*(D/'sql').rglob('*.sql')]
write(D/'LOCK.json',dict(time=time.time(),git=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),generator_git=subprocess.check_output(['git','-C',str(SOURCE),'rev-parse','HEAD'],text=True).strip(),files={str(p.relative_to(ROOT)):sha(p) for p in files},settings=SETTINGS,timeout_s=120,source='https://github.com/avamingli/pg_tpch',generator_banner='3.0.0, package TPC-H-V3.0.1',repo_dirty=True))
