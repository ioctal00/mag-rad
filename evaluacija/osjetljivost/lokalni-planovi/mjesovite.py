#!/usr/bin/env python3
"""Provjeri zajedničku pojavu mehanizama i ponovi H2 uz stroži prag."""
import argparse
from collections import defaultdict
from pathlib import Path

import poredi
import numpy as np

core = poredi.core
test = poredi.test


def oznake_ponavljanja(grane):
    """Zadrži odgovore svake grane prije objedinjavanja ponavljanja."""
    po_regionu = defaultdict(list)
    for grana in grane:
        if grana["campaign_id"] in core.D1_DEV_CAMPAIGNS:
            po_regionu[grana["execution_id"], grana["region"]].append(grana)

    # Isti redoslijed FDW grana unutar regiona kao u aggregate_state_paths.
    ponavljanja = defaultdict(dict)
    for redovi in po_regionu.values():
        redovi.sort(key=lambda red: (red["fdw_branch_id"], red["path_id"]))
        for broj, red in enumerate(redovi):
            kljuc = f'{red["campaign_id"]}:{red["state_id"]}:{red["region"]}:b{broj}'
            ponavljanje = int(red["repetition_id"])
            assert ponavljanje not in ponavljanja[kljuc], (kljuc, ponavljanje)
            assert all(red[ime] in ("true", "false") for ime in core.CORE_TARGETS)
            ponavljanja[kljuc][ponavljanje] = tuple(
                int(red[ime] == "true") for ime in core.CORE_TARGETS
            )
    return ponavljanja


def provjeri_odgovore(familije, odgovori):
    izvrsenja, grane, _ = core.load_inventory()
    ponavljanja = oznake_ponavljanja(grane)
    kljucevi, _ = poredi.matrices(izvrsenja, grane)
    strozi = np.zeros_like(odgovori)
    pregled = []
    for indeks, kljuc in enumerate(kljucevi):
        pon = ponavljanja[kljuc]
        zapisi = np.array([pon[i] for i in sorted(pon)])
        broj_da = zapisi.sum(axis=0)
        kriterij = 2 * broj_da >= len(pon)
        strozi[indeks] = 2 * broj_da > len(pon)
        np.testing.assert_array_equal(odgovori[indeks], kriterij)
        if kriterij.sum() < 2:
            continue
        # U izvršenju mogu biti prisutni i dodatni mehanizmi.
        zajedno = zapisi[:, kriterij].all(axis=1)
        iste = (zapisi == kriterij).all(axis=1)
        pregled.append(dict(
            putanja=kljuc, familija=familije[indeks], ponavljanja=len(pon),
            ista_oznaka=int(iste.sum()), svi_u_istom_izvrsenju=int(zajedno.sum()),
            oznake=" ".join("".join(map(str, zapis)) for zapis in zapisi),
        ))
    assert len(kljucevi) == 1180 and len(pregled) == 201
    assert all(red["svi_u_istom_izvrsenju"] > 0 for red in pregled)
    promjena, = [red for red in pregled if red["ista_oznaka"] != red["ponavljanja"]]
    assert promjena["oznake"] == "1010 1000"
    indeks, = np.flatnonzero(np.any(strozi != odgovori, axis=1))
    assert kljucevi[indeks] == promjena["putanja"]
    assert sum(red["familija"] == promjena["familija"] for red in pregled) == 1
    print("Jedina promjena", promjena["putanja"], promjena["oznake"], flush=True)
    return strozi, pregled


def provjera(izlaz):
    familije, mjere, odgovori, nepotpune, _ = test.load_data()
    strozi, pregled = provjeri_odgovore(familije, odgovori)
    varijante = poredi.variants(mjere, nepotpune, poredi.HERE)
    sve = np.ones(len(odgovori), dtype=bool)
    redovi = []
    for obracun in ("arhiva", "bez_zadataka", "sa_zadacima"):
        for skala in test.SCALES:
            for pravilo, oznake in (("barem_polovina", odgovori), ("vise_od_polovine", strozi)):
                # Prag važi i za opise grupa pri učenju i za izdvojenu familiju.
                ocjene, broj = test.mixed_scores(
                    familije, varijante[obracun]["omjeri"], oznake, sve, sve, skala
                )
                razlike = {ime: ocjene[ime]["FCM-KM"] for ime in sorted(ocjene)}
                interval = core.block_bootstrap_ci(razlike)
                obuhvat = sum(broj.values()), len(broj)
                assert obuhvat == ((201, 11) if pravilo == "barem_polovina" else (200, 10))
                redovi.append(dict(
                    obracun=obracun, skala=skala, pravilo=pravilo,
                    putanje=obuhvat[0], familije=obuhvat[1],
                    razlika=interval["mean"], donja=interval["ci_lo"], gornja=interval["ci_hi"],
                ))
                print(obracun, skala, pravilo, *obuhvat,
                      *(round(interval[k], 6) for k in ("mean", "ci_lo", "ci_hi")), flush=True)
    test.save(izlaz, "mjesovite-ponavljanja.csv", pregled)
    test.save(izlaz, "mjesovite-prag.csv", redovi)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("izlaz", type=Path, help="Novi direktorij za dvije CSV tabele")
    args = parser.parse_args()
    args.izlaz.mkdir(parents=True, exist_ok=False)
    provjera(args.izlaz)
