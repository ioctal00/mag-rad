"""Shared inputs and transport for the SF=1 transfer panel."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
D = ROOT / 'local/tpch-sf1-prenos'
SOURCE = D / 'src/pg_tpch/TPC-H-V3.0.1/dbgen'
SYS = ROOT / 'benchmarks/scripts/experiments'
sys.path.insert(0, str(ROOT / 'benchmarks/rezijski-trosak-upareni'))
sys.path.insert(0, str(SYS))
from pokreni import config, controller, ssh

TAG = 'ct_tpch_sf1_v1'
ORACLE = TAG + '_ref'
FED = TAG + '_global'
STAGE = '/var/tmp/' + TAG
GAC = 'eu-analytics-1'
REGIONS = ('eu','us','apac')
COORDS = tuple(r+'-coord-1' for r in REGIONS)
# Half-open ranges of the first standard column. Orders and lineitem share boundaries.
CUT = {'region':(2,4),'nation':(9,17),'part':(66667,133334),'partsupp':(66667,133334),
       'customer':(50001,100001),'supplier':(3334,6667),'orders':(2000001,4000001),'lineitem':(2000001,4000001)}
KEY = dict(region='r_regionkey',nation='n_nationkey',part='p_partkey',partsupp='ps_partkey',
           customer='c_custkey',supplier='s_suppkey',orders='o_orderkey',lineitem='l_orderkey')
SETTINGS = {'work_mem':'64MB','max_parallel_workers_per_gather':'0','jit':'off',
            'enable_partitionwise_join':'on','enable_partitionwise_aggregate':'on'}
OWNER = 'citracer-tpch-SF1-transfer-20261129'


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False) as f:
        json.dump(obj,f,sort_keys=True,indent=2,ensure_ascii=False,allow_nan=False)
        f.write('\n'); f.flush(); os.fsync(f.fileno())
    os.replace(f.name,path)


def read(path): return json.loads(path.read_text())


def sha(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()


def conn(node):
    key,_,hosts=config()
    base=ssh(key,hosts[node]['ansible_host'])
    return [*base[:-1],'-o','ControlMaster=auto','-o','ControlPersist=60','-o',
            'ControlPath=/tmp/cttpch-%C',base[-1]]


def remote(node,command,data=None,timeout=300):
    p=subprocess.run([*conn(node),command],input=data,capture_output=True,timeout=timeout)
    if p.returncode: raise RuntimeError(f'{node} exit {p.returncode}: {p.stderr.decode(errors="replace")[-1600:]}')
    return p.stdout


def sql(node, statement, db=None, timeout=300):
    db=db or ('analytics' if node==GAC else 'app')
    return remote(node,'sudo -u postgres psql -XqAt -v ON_ERROR_STOP=1 -d '+shlex.quote(db),statement.encode(),timeout).decode().strip()


def mark(phase,info):
    write(D/'checkpoint'/f'{phase}.json',{'time':time.time(),'phase':phase,**info})


def assert_lock():
    import fcntl
    pid=int((D/'lock-holder.pid').read_text()); os.kill(pid,0)
    with (D.parent/'eu-us-apac-gac-vps.lock').open('a') as f:
        try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
    raise RuntimeError('Expected topology lock is free')
