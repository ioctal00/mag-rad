"""Naknadna provjera sastava razvojnog skupa u H2. Koristi samo D1.

OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 dokazi/08-revizija/h2.py

U svakom krugu jedna čitava SQL familija ostaje izvan učenja. Smanjeni
uzorci izvlače se bez vraćanja. Svaki par prirodnog i uravnoteženog uzorka
ima istu veličinu. Izvorni algoritmi, standardizacija i deset početnih
sjemena ostaju jednaki. Svaki transformator i katalog uče se iznova.
"""

import argparse
import json
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PIPELINE = ROOT / 'benchmarks/reprezentacije-v1/cjevovod'
sys.path.insert(0, str(PIPELINE))
import core_utils as core

PODUZORCI = (107, 211, 317, 419, 521)
KATALOG = (2, 4, 6)
METODE = ('KM tvrdo', 'KM meko', 'FCM tvrdo', 'FCM meko')


def razvojni_podaci():
    izvrsenja, putanje, _ = core.load_inventory()
    x, y, familije = [], [], []
    for r in core.aggregate_state_paths(izvrsenja, putanje):
        if r['campaign_id'] not in core.D1_DEV_CAMPAIGNS:
            continue
        v = core.extract_feature_vector(r, 'P_core_8D')
        if v is not None:
            x.append(v)
            y.append([r[t] for t in core.CORE_TARGETS])
            familije.append(r['semantic_sql_family'])
    return np.array(x), np.array(y, dtype=float), np.array(familije)


def procijeni(x, y, ucenje, test):
    skala = core.FrozenScaler('zscore').fit(x[ucenje])
    z = skala.transform(x[ucenje])
    z_test = skala.transform(x[test])
    mjesovite = y[test].sum(axis=1) >= 2
    greske = defaultdict(list)
    for k in KATALOG:
        for ime, postupak in [('km', core.fit_kmeans), ('fcm', core.fit_fcm)]:
            centri, _ = postupak(z, k)
            q, _ = core.fit_prototype_profiles(z, y[ucenje], centri, method_family=ime)
            u = core.fcm_membership(z_test, centri)
            najblizi = core.hard_assign(z_test, centri) if ime == 'km' else u.argmax(axis=1)
            for naziv, procjena in [('tvrdo', q[najblizi]), ('meko', u @ q)]:
                metoda = f'{ime.upper()} {naziv}'
                kvadrati = (y[test] - procjena) ** 2
                greske[metoda].append(kvadrati[mjesovite].mean())
    return {metoda: float(np.mean(v)) for metoda, v in greske.items()}


def obradi_familiju(args):
    x, y, familije, izdvojena, broj = args
    test = np.flatnonzero(familije == izdvojena)
    trening = np.flatnonzero(familije != izdvojena)
    # U primarnom H2 poređenju učestvuju samo izostavljene familije s mješovitom putanjom.
    broj_mjesovitih = int((y[test].sum(axis=1) >= 2).sum())
    if broj_mjesovitih == 0:
        return []
    slojevi = [trening[y[trening, 3] == bit] for bit in (0, 1)]
    po_sloju = min(len(s) for s in slojevi)
    rezultati = []

    def dodaj(oznaka, sjeme, indeksi):
        rezultat = procijeni(x, y, indeksi, test)
        rezultati.append({'familija': izdvojena, 'uzorak': oznaka, 'sjeme': sjeme,
                          'broj_za_ucenje': len(indeksi), 'broj_mjesovitih_u_testu': broj_mjesovitih,
                          'udio_upisa_u_ucenju': float(y[indeksi, 3].mean()), 'MSE': rezultat})

    dodaj('puni', 0, trening)
    for sjeme in PODUZORCI:
        prirodni_rng = np.random.default_rng([sjeme, broj, 0])
        balans_rng = np.random.default_rng([sjeme, broj, 1])
        prirodni = prirodni_rng.choice(trening, 2 * po_sloju, replace=False)
        balans = np.concatenate([balans_rng.choice(s, po_sloju, replace=False) for s in slojevi])
        dodaj('prirodni_iste_velicine', sjeme, np.sort(prirodni))
        dodaj('pola_s_upisom', sjeme, np.sort(balans))
    return rezultati


def saberi(redovi):
    po_familiji = defaultdict(list)
    for red in redovi:
        po_familiji[red['familija']].append(red['MSE'])
    prosjeci = {f: {m: float(np.mean([r[m] for r in rs])) for m in METODE}
                for f, rs in sorted(po_familiji.items())}
    delta = {f: m['FCM meko'] - m['KM tvrdo'] for f, m in prosjeci.items()}
    return ({'MSE': {m: float(np.mean([v[m] for v in prosjeci.values()])) for m in METODE},
             'FCM_meko_minus_KM_tvrdo': core.block_bootstrap_ci(delta)}, delta)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--out', type=Path, default=Path(__file__).resolve().parent / 'rezultati')
    out = cli.parse_args().out
    x, y, familije = razvojni_podaci()
    zadaci = [(x, y, familije, f, i) for i, f in enumerate(sorted(set(familije)))]
    with ProcessPoolExecutor(max_workers=5) as radnici:
        redovi = [r for blok in radnici.map(obradi_familiju, zadaci) for r in blok]
    sazetak, delte = {}, {}
    for skup in ('puni', 'prirodni_iste_velicine', 'pola_s_upisom'):
        sazetak[skup], delte[skup] = saberi([r for r in redovi if r['uzorak'] == skup])
    kontrola = delte['prirodni_iste_velicine']
    sazetak['promjena_razlike_usljed_balansiranja'] = core.block_bootstrap_ci(
        {f: delte['pola_s_upisom'][f] - kontrola[f] for f in kontrola})
    po_izvlacenju = []
    for sjeme in PODUZORCI:
        par = {}
        for skup in ('prirodni_iste_velicine', 'pola_s_upisom'):
            izvuceni = [r for r in redovi if r['uzorak'] == skup and r['sjeme'] == sjeme]
            rezultat, _ = saberi(izvuceni)
            par[skup] = rezultat['FCM_meko_minus_KM_tvrdo']['mean']
        po_izvlacenju.append(par)
    sazetak['razlike_po_izvlacenju'] = po_izvlacenju
    # Prvo provjeriti da na punom skupu dobijamo izvorne rezultate po familiji.
    dokaz = json.loads((PIPELINE / 'rezultati_offline/h2_offline_results.json').read_text())['H2_sensitivity_zscore']
    for r in redovi:
        if r['uzorak'] == 'puni':
            for m, original in zip(METODE, ('KM-hard', 'KM-soft', 'FCM-hard', 'FCM-soft')):
                ref = [dokaz['by_K'][str(k)]['methods'][original]['per_fam_brier_mixed'][r['familija']] for k in KATALOG]
                np.testing.assert_allclose(r['MSE'][m], np.mean(ref), atol=1e-7, rtol=0)
    sazetak['broj_razvojnih_familija'] = len(set(familije))
    sazetak['broj_razvojnih_putanja'] = len(y)
    sazetak['broj_mjesovitih_putanja'] = int((y.sum(axis=1) >= 2).sum())
    sazetak['sjemena_za_izvlacenje'] = PODUZORCI
    (out / 'h2-balansiranje.json').write_text(json.dumps(
        {'sazetak': sazetak, 'po_familiji_i_izvlacenju': redovi}, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
