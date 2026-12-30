#!/usr/bin/env python3
"""FCM s fiksnim centrima na logistici. Razlaganje greške na četiri pitanja."""
import json
from itertools import permutations
from pathlib import Path

import numpy as np


def macro(y, f):
    return np.mean([y[f == g].mean(axis=0) for g in np.unique(f)], axis=0)


def podudarnost(core, z, frozen):
    """Brojevi grupa su proizvoljni pa se traži najbolje uparivanje šest oznaka."""
    km = np.array(frozen["kmeans_K6"]["centri"])
    fc = np.array(frozen["fcm_K6"]["centri"])
    hard = np.linalg.norm(z[:, None] - km[None, :], axis=2).argmin(axis=1)
    dominant = core.fcm_membership(z, fc).argmax(axis=1)
    counts = np.zeros((6, 6), dtype=int)
    np.add.at(counts, (hard, dominant), 1)
    return max(sum(counts[i, j] for i, j in enumerate(order))
               for order in permutations(range(6)))


def prenos(core, read, families, x, y):
    folder = Path(__file__).resolve().parents[1] / "podaci"
    frozen = json.loads((folder / "fiksirani_model.json").read_text())
    target = [r for r in read(folder / "putanje.csv") if r["skup"] == "nova logistika"]
    names = frozen["redoslijed_osobina"]
    labels = np.array([[int(r[k]) for k in names] for r in target])
    fam = np.array([r["sql_familija"] for r in target])
    assert (len(fam), len(np.unique(fam))) == (144, 8)

    def col(name):
        return np.array([float(r[name]) for r in target])

    w = col("W")
    assert all((col(k) > 0).all() for k in ("W", "R_g", "C", "KfSf"))
    ln = np.log1p
    inputs = np.column_stack((
        ln(w / col("R_g")), ln(col("T_w") / w), ln(col("T_w_max") / w),
        ln(col("T_c") / w), col("ISF_W"), ln(col("C") / col("KfSf")),
        col("R_f") / col("C"), ln(col("D_rep") / w)
    ))

    # Referenca je ocjena izostavljanjem familija, bez ocjenjivanja na skupu za učenje.
    predictions = np.zeros_like(y)
    for g in np.unique(families):
        test = families == g
        fit = core.FrozenScaler("zscore").fit(x[~test])
        z = fit.transform(x[~test])
        centers, _ = core.fit_fcm(z, k=6, m=2.0)
        profile, _ = core.fit_prototype_profiles(z, y[~test], centers, method_family="fcm")
        predictions[test] = core.fcm_membership(fit.transform(x[test]), centers) @ profile
    dev = macro((predictions - y)**2, families)
    np.testing.assert_allclose(dev.mean(), frozen["razvojna_unakrsna_greska_K6"]["FCM meko"])

    # Skale, centri i učestalosti određeni su na svim razvojnim familijama.
    scale = frozen["standardizacija"]["omjeri_8D"]
    zdev = (x - np.array(scale["sredina"])) / np.array(scale["devijacija"])
    assert podudarnost(core, zdev, frozen) == 1174
    ztest = (inputs - np.array(scale["sredina"])) / np.array(scale["devijacija"])
    centers = np.array(frozen["fcm_K6"]["centri"])
    profile = np.array(frozen["zakljucane_Q_za_provjeru"]["fcm_K6"])
    predictions = core.fcm_membership(ztest, centers) @ profile
    new = macro((predictions - labels)**2, fam)
    assert round(new.mean(), 3) == 0.222
    assert y[y[:, 1] == 1, 3].sum() == y[:, 1].sum() == 74
    assert labels[:, 1].sum() == 30 and labels[labels[:, 1] == 1, 3].sum() == 0
    # MSE daje svakom od četiri pitanja istu težinu.
    change = (new - dev) / len(names)
    return [dict(mehanizam=key, razvojna=dev[i], logistika=new[i], porast=change[i],
                 udio_porasta=change[i] / change.sum()) for i, key in enumerate(names)]
