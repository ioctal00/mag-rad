"""Glavni ogled za jedan uslov: python3 ogled.py A|C|B
Raspored je u raspored.csv. Može se nastaviti: završeni parovi se preskaču."""
import csv, sys
from izvrsenje import *
import stanje, izmjene
PAUZA_S = 2
SNAPSHOT = 'trosak-snimanja-20261215'
POZADINA_SQL = 'SELECT count(*) FROM pg_catalog.pg_class;'
JEDINICA = 'trosak-pozadina'
PLOG = '/var/lib/citracer-controller/trosak-pozadina.log'

def provjeri_zakljucano():
    for p, h in read(D / 'ZAKLJUCANO.json')['fajlovi'].items():
        assert sha(D / p) == h, 'izmijenjen zakljucan fajl: ' + p

def provjeri_klaster(s):
    for n, d in s['cvorovi'].items():
        o = '\n'.join(d['os'])
        assert 'NETEM 0' in o and 'SRV citracer-agent active' in o, n
        assert read(D / 'ZAKLJUCANO.json')['biblioteka_sha256'] in o and d['mapirano']['citracer'] and not d['mapirano']['auto_explain'], n
        assert int([x for x in d['os'] if x.startswith('DISK')][0].split()[1]) > 2 * 2**30, n + ' prostor'
        assert d['aktivni'] == 0, (n, 'drugi aktivni klijenti', d['klijenti'])

def pozadina_start():
    cmd = (f"rm -f {PLOG}; printf '%s' {shlex.quote(POZADINA_SQL)} > /var/lib/citracer-controller/trosak-pozadina.sql; "
           f"systemd-run --unit={JEDINICA} --uid=citracer_controller -p EnvironmentFile=/etc/citracer-controller/controller.env "
           f"-p RuntimeMaxSec=14400 -p StandardOutput=append:{PLOG} -p StandardError=append:{PLOG} "
           "pgbench -n -h 127.0.0.1 -U postgres -c 4 -j 4 -T 14000 -P 1 --progress-timestamp "
           "-f /var/lib/citracer-controller/trosak-pozadina.sql analytics")
    izmjene.zapisi(faza='uslov C', stanje='namjera', cvor=GAC, naredba=cmd, obratna='systemctl stop ' + JEDINICA)
    remote(GAC, cmd); time.sleep(15)

def klijenata():
    return int(sql(GAC, "SELECT count(*) FROM pg_stat_activity WHERE application_name='pgbench'"))

def pozadina_stop(folder):
    remote(GAC, f'systemctl stop {JEDINICA} 2>/dev/null; systemctl reset-failed {JEDINICA} 2>/dev/null; true')
    (folder / 'pozadina.log').write_bytes(remote_bytes(GAC, f'cat {PLOG}'))
    remote(GAC, f'rm -f {PLOG} /var/lib/citracer-controller/trosak-pozadina.sql')
    assert klijenata() == 0
    izmjene.zapisi(faza='uslov C', stanje='zaustavljeno', cvor=GAC)

def main(uslov):
    assert CELIJA == (uslov == 'B')
    provjeri_zakljucano(); izmjene.provjeri_mjerno()
    out = D / 'mjerenja' / uslov; out.mkdir(parents=True, exist_ok=True)
    dn = out / 'izvrsenja.jsonl'
    staro = [json.loads(l) for l in dn.read_text().splitlines()] if dn.exists() else []
    ref = {int(k): v for k, v in read(D / 'ZAKLJUCANO.json')['ocekivani_odgovori'].items()}
    oz = time.strftime('%H%M%S', time.gmtime())
    s = stanje.snimi(); write(out / f'stanje-prije-{oz}.json', s); provjeri_klaster(s)
    f = dn.open('a', buffering=1)
    def upisi(r): f.write(json.dumps(r, ensure_ascii=False) + '\n'); f.flush(); os.fsync(f.fileno())
    if uslov == 'C': pozadina_start()
    try:
        with controller() as api:
            assert not [r for r in api('/v1/runs?limit=500')['runs'] if r['status'] in ('queued', 'running')]
            for red in csv.DictReader((D / 'raspored.csv').open()):
                krug, u, prvi = int(red['krug']), int(red['upit']), red['prvi']
                par = f'{uslov}-k{krug}-u{u}'
                moji = [r for r in staro if r['par'] == par and r['vrsta'] == 'par']
                if any(r['ispravan'] for r in moji): continue
                for pokusaj in range(len(moji) + 1, 3):
                    krak = {}
                    for nacin in (('bez', 'sa') if prvi == 'bez' else ('sa', 'bez')):
                        lab = f'trosak-{oz}-{par}-p{pokusaj}-{nacin}'.lower()
                        time.sleep(PAUZA_S)
                        n0 = klijenata() if uslov == 'C' else 0
                        upisi(dict(vrsta='namjera', utc=utc(), par=par, pokusaj=pokusaj, nacin=nacin, oznaka=lab))
                        try:
                            r = bez(u, lab) if nacin == 'bez' else sa(api, u, lab, SNAPSHOT)
                        except Exception as e:
                            r = dict(status='greska_izvrsioca', ispravno=False, greska=repr(e)[:1500])
                        n1 = klijenata() if uslov == 'C' else 0
                        krak[nacin] = dict(r, oznaka=lab, pozadinskih_klijenata=[n0, n1])
                    if krak['sa'].get('run_id'):
                        try: preuzmi(krak['sa'], out / 'tragovi')
                        except Exception as e: krak['sa'].update(ispravno=False, greska='preuzimanje: ' + repr(e)[:800])
                    for nacin in krak:
                        r = krak[nacin]
                        if uslov == 'C' and r['pozadinskih_klijenata'] != [4, 4]: r.update(ispravno=False, greska='pozadina')
                        if r.get('odgovor') != ref[u]: r.update(ispravno=False, greska=(r.get('greska') or '') + ' odgovor odstupa')
                        upisi(dict(vrsta='izvrsenje', uslov=uslov, krug=krug, upit=u, par=par, pokusaj=pokusaj, nacin=nacin,
                                   prvi_u_paru=nacin == prvi, zagrijavanje=krug == 0, **r))
                    ok = krak['bez'].get('ispravno') and krak['sa'].get('ispravno') and krak['bez']['result_sha256'] == krak['sa']['result_sha256']
                    upisi(dict(vrsta='par', par=par, pokusaj=pokusaj, ispravan=bool(ok)))
                    a, b = krak['bez'].get('duration_ms') or 0, krak['sa'].get('duration_ms') or 0
                    print(utc(), par, f'p{pokusaj}', f'bez {a:.0f}  sa {b:.0f}  razlika {b-a:+.0f}', 'OK' if ok else 'NEISPRAVAN ' + str([krak[x].get('greska') for x in krak]), flush=True)
                    if ok: break
                else:
                    print('PAR NIJE USPIO NI IZ DRUGOG POKUSAJA', par, flush=True)
    finally:
        if uslov == 'C': pozadina_stop(out)
        s = stanje.snimi(); write(out / f'stanje-poslije-{oz}.json', s)
    provjeri_klaster(s); izmjene.provjeri_mjerno()
    print('ZAVRSENO', uslov, flush=True)

if __name__ == '__main__': main(sys.argv[1])
