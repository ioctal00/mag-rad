"""izvrsenja.csv i rezultati.csv iz mjerenja/*/izvrsenja.jsonl"""
import csv, json
from pathlib import Path
from statistics import median
D = Path(__file__).resolve().parent.parent
IME = {1: 'regionalno brojanje', 2: 'FDW tok', 3: 'GAC obrada', 4: 'nekolocirano spajanje'}
redovi, rez = [], []
for uslov in 'ACB':
    p = D / 'mjerenja' / uslov / 'izvrsenja.jsonl'
    if not p.exists(): continue
    z = [json.loads(l) for l in p.read_text().splitlines()]
    dobri = {(r['par'], r['pokusaj']) for r in z if r['vrsta'] == 'par' and r['ispravan']}
    iz = [r for r in z if r['vrsta'] == 'izvrsenje']
    for r in iz:
        redovi.append(dict(uslov=uslov, krug=r['krug'], upit=r['upit'], naziv=IME[r['upit']], par=r['par'], pokusaj=r['pokusaj'], snimanje='da' if r['nacin'] == 'sa' else 'ne',
            prvi_u_paru=int(r['prvi_u_paru']), zagrijavanje=int(r['zagrijavanje']), pocetak_unix=r.get('started_at_unix'), kraj_unix=r.get('finished_at_unix'),
            trajanje_ms=r.get('duration_ms'), zahtjev_do_traga_ms=r.get('zahtjev_do_traga_ms'), status=r['status'], ispravno=int(bool(r.get('ispravno'))),
            par_u_obracunu=int((r['par'], r['pokusaj']) in dobri and not r['zagrijavanje']), odgovor_sha256=r.get('result_sha256'), run_id=r.get('run_id'),
            trag_potpun=r.get('complete'), gubitak=r.get('gubitak'), arhiva_sha256=r.get('arhiva_sha256'), greska=r.get('greska')))
    for u in IME:
        par = {}
        for r in iz:
            if r['upit'] == u and not r['zagrijavanje'] and (r['par'], r['pokusaj']) in dobri: par.setdefault(r['par'], {})[r['nacin']] = r['duration_ms']
        if not par: continue
        a, b = [v['bez'] for v in par.values()], [v['sa'] for v in par.values()]
        d = [y - x for x, y in zip(a, b)]; pr = [100 * (y / x - 1) for x, y in zip(a, b)]; sp = sum(x > 0 for x in d)
        rez.append(dict(uslov=uslov, upit=u, naziv=IME[u], parova=len(par), medijan_bez_ms=median(a), medijan_sa_ms=median(b), medijan_razlike_ms=median(d), medijan_razlike_pct=median(pr),
            min_razlika_ms=min(d), max_razlika_ms=max(d), min_razlika_pct=min(pr), max_razlika_pct=max(pr), parova_sporije_sa=sp,
            zakljucak='sporije u svim parovima' if sp == len(d) else 'brže u svim parovima' if sp == 0 else 'razlika nije jasna'))
for ime, r in (('izvrsenja.csv', redovi), ('rezultati.csv', rez)):
    with (D / ime).open('w', newline='') as f:
        w = csv.DictWriter(f, r[0].keys(), lineterminator='\n'); w.writeheader(); w.writerows(r)
for r in rez: print(r['uslov'], r['upit'], r['naziv'], r['parova'], *(f"{r[k]:.1f}" for k in ('medijan_bez_ms','medijan_sa_ms','medijan_razlike_ms','medijan_razlike_pct','min_razlika_ms','max_razlika_ms')), r['parova_sporije_sa'], r['zakljucak'])
