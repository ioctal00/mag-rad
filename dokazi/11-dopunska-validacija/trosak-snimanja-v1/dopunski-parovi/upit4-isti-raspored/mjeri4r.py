"""proba | mjeri   (OGLED_OKRUZENJE=celija)"""
import itertools, sys, threading
sys.dont_write_bytecode = True
from pathlib import Path
N = Path(__file__).resolve().parent
sys.path.insert(0, str(N.parents[1] / 'skripte'))
from izvrsenje import *
import stanje, izmjene
assert CELIJA
KO = 'eu-coord-1'; CVOROVI = [GAC, KO, 'eu-worker-1', 'eu-worker-2']
NACINI = ('obicno', 'raspored', 'sa')
ULOGA = 'ALTER ROLE postgres IN DATABASE app '
SNAP = 'trosak-upit4-isti-raspored-20261215'
ODGOVOR = read(D / 'ZAKLJUCANO.json')['ocekivani_odgovori']['4']
VIDLJIVO = "SELECT current_setting('citus.enable_local_execution')"

KLJUCEVI = {'session_preload_libraries': "'auto_explain'", 'auto_explain.log_analyze': 'on', 'auto_explain.log_timing': 'off', 'auto_explain.log_buffers': 'off', 'auto_explain.log_min_duration': '2000000000'}
VID = "SELECT strpos(pg_read_file('/proc/self/maps'),'auto_explain.so')>0"
def raspored(ukljuci):
    sql(KO, ';'.join(ULOGA + (f'SET {k} TO {v}' if ukljuci else f'RESET {k}') for k, v in KLJUCEVI.items()), db='postgres')
    assert sql(KO, VID) == ('t' if ukljuci else 'f')
    if ukljuci: assert sql(KO, "SELECT current_setting('auto_explain.log_analyze')||current_setting('auto_explain.log_timing')||current_setting('auto_explain.log_min_duration')") == 'onoff2000000s'.replace('2000000s', sql(KO, "SELECT current_setting('auto_explain.log_min_duration')"))

def jedno(api, nacin, oznaka):
    raspored(nacin == 'raspored')
    try:
        time.sleep(2)
        r = sa(api, 4, oznaka, SNAP) if nacin == 'sa' else bez(4, oznaka)
    finally: raspored(False)
    if nacin == 'sa': preuzmi(r, N / 'tragovi')
    r['ispravno'] = bool(r['ispravno'] and r['odgovor'] == ODGOVOR)
    return r

# svake sekunde: vrijeme, /proc/stat cpu red, CPU po servisu (usec), sektori diska
UZORAK = r"""import time,glob
def cg(s):
    try: return int(open(s+'/cpu.stat').readline().split()[1])
    except OSError: return -1
B='/sys/fs/cgroup/system.slice/'
P=[(glob.glob(B+p) or [B+'nema'])[0] for p in ('system-postgresql.slice','citracer-agent.service','citracer-controller.service')]
while True:
    v=open('/proc/stat').readline().split()[1:9]
    d=[l.split() for l in open('/proc/diskstats')]; d=[x for x in d if x[2] in ('vda','sda','nvme0n1')]
    print('%.3f'%time.time(),*v,*map(cg,P),sum(int(x[5]) for x in d),sum(int(x[9]) for x in d),flush=True)
    time.sleep(1-time.time()%1)"""
class Uzorci:
    def __enter__(s):
        s.p = []
        for n in CVOROVI:
            f = (N / f'uzorci-{n}.txt').open('ab')
            s.p.append(subprocess.Popen([*conn(n), 'exec python3 -u -c ' + shlex.quote(UZORAK)], stdin=subprocess.DEVNULL, stdout=f))
        time.sleep(3); assert all(p.poll() is None for p in s.p); return s
    def __exit__(s, *a):
        for p in s.p: p.terminate()
        for n in CVOROVI: remote(n, "pkill -f 'import time,glo[b]' || true")

def proba():
    AKT = ("SELECT count(*) FILTER (WHERE application_name LIKE 'citus_internal%' AND query ~ 'JOIN' AND state='active'), count(*) FILTER (WHERE application_name LIKE 'citus_internal%' AND state='active') FROM pg_stat_activity")
    with controller() as api:
        for nacin in NACINI:
            kraj, red = threading.Event(), []
            def gledaj():
                while not kraj.is_set(): red.append([round(time.time(), 2), sql(KO, AKT)]); time.sleep(.3)
            t = threading.Thread(target=gledaj); t.start()
            try: r = jedno(api, nacin, 'upit4r-proba-' + nacin)
            finally: kraj.set(); t.join()
            red = [x for x in red if r['started_at_unix'] <= x[0] <= r['finished_at_unix']]
            write(N / f'proba-{nacin}.json', dict(trajanje_ms=r['duration_ms'], ispravno=r['ispravno'], uzorci=red, stderr=r.get('stderr')))
            print(nacin, round(r['duration_ms']), r['ispravno'], 'najvise istovremenih spajanja na koordinatoru:', max(int(x[1].split('|')[0]) for x in red), 'svih zadataka:', max(int(x[1].split('|')[1]) for x in red), flush=True)

def mjeri():
    red = [('obicno', 'raspored', 'sa')] + list(itertools.permutations(NACINI)) + list(reversed(list(itertools.permutations(NACINI))))
    izmjene.provjeri_mjerno(); dn = N / 'izvrsenja.jsonl'
    assert not dn.exists()
    s = stanje.snimi(); write(N / 'stanje-prije.json', s); assert all(d['aktivni'] == 0 for d in s['cvorovi'].values())
    with dn.open('a', buffering=1) as f, Uzorci() as uz, controller() as api:
        for b, nacini in enumerate(red):
            for pokusaj in (1, 2):
                blok = []
                for m, nacin in enumerate(nacini):
                    oz = f'upit4r-b{b:02d}-p{pokusaj}-{nacin}'
                    try: r = jedno(api, nacin, oz)
                    except Exception as e: r = dict(ispravno=False, greska=repr(e)[:800], duration_ms=0)
                    r.update(blok=b, mjesto=m + 1, nacin=nacin, pokusaj=pokusaj, oznaka=oz, zagrijavanje=b == 0)
                    f.write(json.dumps(r, ensure_ascii=False) + '\n'); blok.append(r)
                    assert all(p.poll() is None for p in uz.p), 'uzorkovanje prekinuto'
                print(utc(), b, pokusaj, *(f"{r['nacin']} {r['duration_ms']:.0f}{'' if r['ispravno'] else ' NEISPRAVNO ' + str(r.get('greska'))}" for r in blok), flush=True)
                if all(r['ispravno'] for r in blok): break
    raspored(False); write(N / 'stanje-poslije.json', stanje.snimi()); print('ZAVRSENO')

if __name__ == '__main__': {'proba': proba, 'mjeri': mjeri}[sys.argv[1]]()
