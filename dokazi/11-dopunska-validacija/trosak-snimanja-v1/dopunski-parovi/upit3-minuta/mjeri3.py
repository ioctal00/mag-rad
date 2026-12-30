import sys; sys.dont_write_bytecode = True
from pathlib import Path
N = Path(__file__).resolve().parent; sys.path.insert(0, str(N.parents[1] / 'skripte'))
from izvrsenje import *
assert not CELIJA
UZ = r"""import time
G='/sys/fs/cgroup/system.slice/system-postgresql.slice/cpu.stat'
while True:
    v=open('/proc/stat').readline().split()[1:9]; print('%.3f'%time.time(),*v,open(G).readline().split()[1],flush=True); time.sleep(.2-time.time()%.2)"""
ref = read(D / 'ZAKLJUCANO.json')['ocekivani_odgovori']['3']
assert sql(GAC, "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND state<>'idle' AND pid<>pg_backend_pid()") == '0'
f = (N / 'uzorci.txt').open('wb'); p = subprocess.Popen([*conn(GAC), 'exec python3 -u -c ' + shlex.quote(UZ)], stdin=subprocess.DEVNULL, stdout=f)
kas = .8  # od naredbe do pocetka upita; ispravlja se po izmjerenom
try:
    with (N / 'izvrsenja.jsonl').open('x', buffering=1) as o:
        for i in range(41):
            cilj = 27 if i % 2 else 57
            t = time.time(); c = t // 60 * 60 + cilj
            while c - kas < t + 2: c += 60
            time.sleep(c - kas - time.time()); t = time.time()
            r = bez(3, f'upit3-minuta-{i:02d}'); kas = r['started_at_unix'] - t
            r.update(red=i, cilj=cilj, zagrijavanje=i == 0, ispravno=r['ispravno'] and r['odgovor'] == ref); r.pop('sesija'); o.write(json.dumps(r) + '\n')
            print(i, cilj, '%.2f' % (r['started_at_unix'] % 60), round(r['duration_ms']), r['ispravno'], flush=True)
finally:
    p.terminate(); remote(GAC, "pkill -f 'import tim[e]' || true")
