import sys; sys.dont_write_bytecode = True
from pathlib import Path
N = Path(__file__).resolve().parent; sys.path.insert(0, str(N.parents[1] / 'skripte'))
from izvrsenje import *
import izmjene, stanje
assert not CELIJA
izmjene.DNEVNIK = N / 'izmjene.jsonl'
UZ = r"""import time
G='/sys/fs/cgroup/system.slice/system-postgresql.slice/cpu.stat'
while True:
    v=open('/proc/stat').readline().split()[1:9]; print('%.3f'%time.time(),*v,open(G).readline().split()[1],flush=True); time.sleep(.2-time.time()%.2)"""
ref = read(D / 'ZAKLJUCANO.json')['ocekivani_odgovori']['3']
def uloge(): return {n: sql(n, izmjene.ULOGA, db='postgres') for n in REGIONALNI}
prije = uloge(); assert all('session_preload_libraries=auto_explain' in v for v in prije.values())
s = stanje.snimi(); write(N / 'stanje-prije.json', s); assert all(d['aktivni'] == 0 for d in s['cvorovi'].values())
kas = {'bez': .8, 'sa': .8}; p = None
try:
    for n in REGIONALNI: izmjene.izvrsi('primjena', n, 'postgres', izmjene.OFF, izmjene.ON)
    assert all(sql(n, izmjene.MAP) == 'f' for n in REGIONALNI)
    p = subprocess.Popen([*conn(GAC), 'exec python3 -u -c ' + shlex.quote(UZ)], stdin=subprocess.DEVNULL, stdout=(N / 'uzorci.txt').open('wb'))
    with (N / 'izvrsenja.jsonl').open('x', buffering=1) as o, controller() as api:
        for i in range(21):
            par = {}
            for nacin, cilj in zip(('bez', 'sa') if i % 2 else ('sa', 'bez'), (12, 42)):
                t = time.time(); c = t // 60 * 60 + cilj
                while c - kas[nacin] < t + .5: c += 60
                time.sleep(c - kas[nacin] - time.time()); t = time.time(); oz = f'upit3-parovi-{i:02d}-{nacin}'
                r = bez(3, oz) if nacin == 'bez' else sa(api, 3, oz, 'trosak-upit3-parovi-20261215')
                kas[nacin] = min(5, max(0, r['started_at_unix'] - t)); r.update(par_br=i, nacin=nacin, mjesto=len(par) + 1, zagrijavanje=i == 0); par[nacin] = r
            preuzmi(par['sa'], N / 'tragovi')
            for r in par.values():
                r['ispravno'] = bool(r['ispravno'] and r['odgovor'] == ref); o.write(json.dumps(r, ensure_ascii=False) + '\n')
            a, b = par['bez'], par['sa']; print(i, 'pocetak %.1f %.1f' % (a['started_at_unix'] % 60, b['started_at_unix'] % 60), f"bez {a['duration_ms']:.0f} sa {b['duration_ms']:.0f} razlika {b['duration_ms']-a['duration_ms']:+.0f}", a['ispravno'] and b['ispravno'], flush=True)
finally:
    if p: p.terminate(); remote(GAC, "pkill -f 'import tim[e]' || true")
    for n in REGIONALNI:
        if sql(n, izmjene.ULOGA, db='postgres') != prije[n]: izmjene.izvrsi('povratak', n, 'postgres', izmjene.ON, izmjene.OFF)
    poslije = uloge(); ok = all(sorted(json.loads(poslije[n])) == sorted(json.loads(prije[n])) for n in prije) and all(sql(n, izmjene.MAP) == 't' for n in REGIONALNI)
    write(N / 'stanje-poslije.json', stanje.snimi()); print('POVRATAK', 'POTVRDJEN' if ok else 'NIJE POTVRDJEN', flush=True)
