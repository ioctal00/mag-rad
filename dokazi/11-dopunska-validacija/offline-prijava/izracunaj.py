#!/usr/bin/env python3
"""Offline dopuna pokazatelja iz prijave teme (bez klastera, bez ponovnog učenja).

1. Važnost pokazatelja I_{j,m} = |mu_{j,m} - xbar_m| / s_m (prijava, Odj. 1.8)
   nad 1.180 razvojnih putanja i zaključanim FCM K=6 (m=2) modelom.
2. Indeksi valjanosti (Silhouette, FPC, PE, Xie-Beni, CH, DB) nad zaključanim
   centrima K = 2, 4, 6, 8, 12, 16 iz model_freeze_v1_1_zscore.json (P_core_8D).
3. Zapis okruženja i kontrolnih suma ulaza za reproducibilnost.

Pokretanje iz bilo kojeg direktorija:
    python3 dokazi/11-dopunska-validacija/offline-prijava/izracunaj.py
Zavisnosti: Python >= 3.10, numpy, pandas (bez sklearn/scipy).
"""
from __future__ import annotations

import hashlib
import json
import platform
import sys
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
EVAL = ROOT / "evaluacija" / "podaci"
FREEZE = ROOT / "dokazi" / "06-reprezentacije-v1" / "modeli" / "model_freeze_v1_1_zscore.json"
PROTO = ROOT / "dokazi" / "06-reprezentacije-v1" / "modeli" / "learned_prototypes_k6.json"
SWEEP = ROOT / "dokazi" / "04-h2-grupisanje" / "path-clustering-v2" / "sweep.csv"

KOORD = ["DRF=W/R_g", "T_w/W", "T_w,max/W", "T_c/W", "ISF_W", "C/(K_f S_f)", "R_f/C", "D_rep/W"]
LOG1P = [True, True, True, True, False, True, False, True]
# Fizičke grupe pokazatelja korištene u ablaciji RQ4 (Pogl. 9, Slika h1-faza2-abcd a)
GRUPA = {
    "DRF=W/R_g": "regionalna redukcija",
    "T_w/W": "privremeni upis (spill)",
    "T_w,max/W": "privremeni upis (spill)",
    "T_c/W": "privremeni upis (spill)",
    "ISF_W": "neravnomjernost",
    "C/(K_f S_f)": "FDW dohvat",
    "R_f/C": "GAC filter",
    "D_rep/W": "repartition",
}
# FCM indeks -> K-means indeks i naziv (poklapanje po n_dom i q_k, Pogl. 10 Slika 13)
FCM_U_KM = {0: 2, 1: 0, 2: 1, 3: 4, 4: 3, 5: 5}


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def log_omjeri(df: pd.DataFrame) -> np.ndarray:
    """Identično evaluacija/03_h2_prototipovi.ipynb::izracunaj_log_omjere."""
    sirovi = sirovi_omjeri(df)
    x = sirovi.copy()
    idx = [i for i, l in enumerate(LOG1P) if l]
    x[:, idx] = np.log1p(x[:, idx])
    return x


def sirovi_omjeri(df: pd.DataFrame) -> np.ndarray:
    return np.column_stack([
        df["W"] / df["R_g"], df["T_w"] / df["W"], df["T_w_max"] / df["W"],
        df["T_c"] / df["W"], df["ISF_W"], df["C"] / df["KfSf"],
        df["R_f"] / df["C"], df["D_rep"] / df["W"],
    ]).astype(float)


def kv_udaljenosti(z: np.ndarray, c: np.ndarray) -> np.ndarray:
    return ((z[:, None, :] - c[None, :, :]) ** 2).sum(axis=2)


def fcm_pripadnosti(d2: np.ndarray, m: float = 2.0) -> np.ndarray:
    """Standardna FCM pripadnost u_ij = 1 / sum_k (d_ij/d_ik)^(2/(m-1))."""
    d2 = np.maximum(d2, 1e-24)
    w = d2 ** (-1.0 / (m - 1.0))
    return w / w.sum(axis=1, keepdims=True)


def silhouette(z: np.ndarray, oznake: np.ndarray) -> tuple[float, np.ndarray]:
    """Euklidski silhouette nad dominantnim oznakama (konvencija sklearn: s=0 za singleton)."""
    D = np.sqrt(np.maximum(kv_udaljenosti(z, z), 0.0))
    k = np.unique(oznake)
    n = len(z)
    sume = np.stack([D[:, oznake == c].sum(axis=1) for c in k], axis=1)
    vel = np.array([(oznake == c).sum() for c in k])
    poz = np.searchsorted(k, oznake)
    a = sume[np.arange(n), poz] / np.maximum(vel[poz] - 1, 1)
    b_mat = sume / vel[None, :]
    b_mat[np.arange(n), poz] = np.inf
    b = b_mat.min(axis=1)
    s = np.where(vel[poz] > 1, (b - a) / np.maximum(a, b), 0.0)
    return float(s.mean()), s


def calinski_harabasz(z, oznake):
    k = np.unique(oznake)
    g = z.mean(axis=0)
    B = sum((oznake == c).sum() * ((z[oznake == c].mean(0) - g) ** 2).sum() for c in k)
    W = sum(((z[oznake == c] - z[oznake == c].mean(0)) ** 2).sum() for c in k)
    n, K = len(z), len(k)
    return float(B / (K - 1) / (W / (n - K)))


def davies_bouldin(z, oznake):
    k = np.unique(oznake)
    cen = np.array([z[oznake == c].mean(0) for c in k])
    S = np.array([np.sqrt(((z[oznake == c] - cen[i]) ** 2).sum(1)).mean() for i, c in enumerate(k)])
    M = np.sqrt(kv_udaljenosti(cen, cen))
    R = (S[:, None] + S[None, :]) / np.where(M > 0, M, np.inf)
    np.fill_diagonal(R, -np.inf)
    return float(R.max(axis=1).mean())


def fuzzy_indeksi(z, centri, m=2.0):
    d2 = kv_udaljenosti(z, centri)
    u = fcm_pripadnosti(d2, m)
    n, K = u.shape
    fpc = float((u ** 2).sum() / n)
    pe = float(-(u * np.log(np.maximum(u, 1e-300))).sum() / n)
    J = float(((u ** m) * d2).sum())
    cc = kv_udaljenosti(centri, centri)
    np.fill_diagonal(cc, np.inf)
    xb = J / (n * cc.min())
    return {
        "FPC": fpc,
        "FPC_normalizovan": (K * fpc - 1) / (K - 1),
        "PE": pe,
        "PE_normalizovana": pe / np.log(K),
        "Xie_Beni": float(xb),
        "J_m": J,
        "min_kv_razmak_centara": float(cc.min()),
        "max_pripadnost_medijan": float(np.median(u.max(1))),
        "udio_max_pripadnost_ispod_0_5": float((u.max(1) < 0.5).mean()),
    }, u


def main() -> None:
    putanje = pd.read_csv(EVAL / "putanje.csv")
    model = json.loads((EVAL / "fiksirani_model.json").read_text(encoding="utf-8"))
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    proto = json.loads(PROTO.read_text(encoding="utf-8"))

    dev = putanje[putanje["skup"] == "razvojni"].reset_index(drop=True)
    assert len(dev) == 1180 and dev["sql_familija"].nunique() == 20
    X = log_omjeri(dev)
    mu = np.array(model["standardizacija"]["omjeri_8D"]["sredina"])
    sd = np.array(model["standardizacija"]["omjeri_8D"]["devijacija"])
    assert np.allclose(X.mean(0), mu, atol=1e-9) and np.allclose(X.std(0), sd, atol=1e-9)
    fr8 = freeze["models_by_rep"]["P_core_8D"]
    assert np.allclose(fr8["scaler"]["center"], mu) and np.allclose(fr8["scaler"]["scale"], sd)
    Z = (X - mu) / sd

    C_FCM = np.array(model["fcm_K6"]["centri"])
    C_KM = np.array(model["kmeans_K6"]["centri"])
    assert np.allclose(C_FCM, fr8["by_K"]["6"]["fcm"]["centers"])
    assert np.allclose(C_KM, fr8["by_K"]["6"]["km"]["centers"])

    provjere: list[dict] = []

    def ok(naziv, izr, ocek, tol):
        prosao = bool(abs(izr - ocek) <= tol)
        provjere.append({"provjera": naziv, "izracunato": izr, "ocekivano": ocek, "tol": tol, "ok": prosao})
        assert prosao, (naziv, izr, ocek)

    # ---------- Kontrola da projekcija reproducira zaključane fitove ----------
    d2_f = kv_udaljenosti(Z, C_FCM)
    U = fcm_pripadnosti(d2_f)
    dom_f = U.argmax(1)
    d2_k = kv_udaljenosti(Z, C_KM)
    dom_k = d2_k.argmin(1)
    ok("FCM K=6 ciljna funkcija J_2", float(((U ** 2) * d2_f).sum()), fr8["by_K"]["6"]["fcm"]["objective"], 1e-3)
    ok("KM K=6 SSE", float(d2_k.min(1).sum()), fr8["by_K"]["6"]["km"]["objective"], 1e-3)
    for c in proto["v1_1_zscore"]["methods"]["fcm"]["clusters"]:
        j = c["cluster_index"]
        ok(f"FCM C{j} n_dom", int((dom_f == j).sum()), c["n_dominant"], 0)
        ok(f"FCM C{j} sum u", float(U[:, j].sum()), c["n_soft_u"], 0.05)
    for c in proto["v1_1_zscore"]["methods"]["km"]["clusters"]:
        j = c["cluster_index"]
        ok(f"KM C{j} n_dom", int((dom_k == j).sum()), c["n_dominant"], 0)
    # K-means centar = aritmetička sredina dominantnih članova (Lloydov fiksni punkt)
    km_sredine = np.array([Z[dom_k == j].mean(0) for j in range(6)])
    ok("KM centri = sredine klastera (max |razlika|)", float(np.abs(km_sredine - C_KM).max()), 0.0, 1e-6)
    # FCM centar = sum u^2 z / sum u^2 (fiksni punkt FCM za m=2)
    fcm_v = (U.T ** 2 @ Z) / (U.T ** 2).sum(1, keepdims=True)
    ok("FCM centri = sum u^2 z / sum u^2 (max |razlika|)", float(np.abs(fcm_v - C_FCM).max()), 0.0, 1e-3)

    # Tabela 27: povratna transformacija centara
    def nazad(c):
        x = c * sd + mu
        return np.where(LOG1P, np.expm1(x), x)

    t27 = {("KM", 2, 3): 48.5, ("KM", 5, 0): 1341, ("KM", 0, 4): 0.99, ("KM", 3, 1): 47.4,
           ("KM", 1, 6): 0.70, ("KM", 4, 7): 54.0, ("FCM", 0, 3): 46.6, ("FCM", 5, 0): 1095,
           ("FCM", 1, 4): 0.98, ("FCM", 4, 1): 37.4, ("FCM", 2, 6): 0.62, ("FCM", 3, 7): 50.4}
    for (alg, j, mm), v in t27.items():
        c = (C_KM if alg == "KM" else C_FCM)[j]
        val = float(nazad(c)[mm])
        ok(f"Tabela 27 {alg} C{j} {KOORD[mm]}", val, v, 0.5 if v > 100 else 0.051)

    # ---------- 1. Važnost pokazatelja I_{j,m} ----------
    km_naziv = model["nazivi_prototipova_kmeans"]
    redovi = []
    W = U / U.sum(0, keepdims=True)  # normalizovane težine po prototipu
    X_raw = sirovi_omjeri(dev)
    prostori = {
        "z": Z,                    # z-prostor: xbar=0, s=1
        "log_omjer": X,            # transformisani x~_m (ln(1+x) gdje važi)
        "sirovi_omjer": X_raw,     # fizički omjer bez ln(1+x) (osjetljivost)
    }
    I = {}
    for ime, M in prostori.items():
        xbar, s = M.mean(0), M.std(0)
        muj = W.T @ M
        I[ime] = np.abs(muj - xbar) / s
    assert np.allclose(I["z"], I["log_omjer"], atol=1e-10)  # afina invarijantnost
    # Tvrda (dominantna) varijanta za K-means: I = |v_jm| tačno
    I_km = np.abs(np.array([Z[dom_k == j].mean(0) for j in range(6)]))
    assert np.allclose(I_km, np.abs(C_KM), atol=1e-6)

    for j in range(6):
        kj = FCM_U_KM[j]
        for mm, kname in enumerate(KOORD):
            redovi.append({
                "fcm_prototip": f"C{j}",
                "km_ekvivalent": f"C{kj}",
                "arhetip": km_naziv[str(kj)],
                "n_dom": int((dom_f == j).sum()),
                "sum_u": round(float(U[:, j].sum()), 3),
                "pokazatelj": kname,
                "grupa": GRUPA[kname],
                "mu_z": float((W.T @ Z)[j, mm]),
                "I_jm": float(I["z"][j, mm]),
                "abs_v_fcm": float(abs(C_FCM[j, mm])),
                "abs_v_km": float(abs(C_KM[kj, mm])),
                "I_sirovi_omjer": float(I["sirovi_omjer"][j, mm]),
                "centar_fizicki_fcm": float(nazad(C_FCM[j])[mm]),
            })
    imp = pd.DataFrame(redovi)
    imp["rang_I"] = imp.groupby("fcm_prototip")["I_jm"].rank(ascending=False, method="first").astype(int)
    imp["rang_v_fcm"] = imp.groupby("fcm_prototip")["abs_v_fcm"].rank(ascending=False, method="first").astype(int)
    imp.to_csv(OUT / "vaznost_I_jm.csv", index=False, float_format="%.6f")

    # Matrice (široki format) za ugradnju
    sirok = imp.pivot(index="fcm_prototip", columns="pokazatelj", values="I_jm")[KOORD]
    sirok.to_csv(OUT / "vaznost_I_jm_matrica.csv", float_format="%.3f")

    # Top-3 i poređenje s |v_jm|
    top = []
    for j in range(6):
        p = imp[imp.fcm_prototip == f"C{j}"].sort_values("I_jm", ascending=False)
        pv = imp[imp.fcm_prototip == f"C{j}"].sort_values("abs_v_fcm", ascending=False)
        rI = p["I_jm"].to_numpy()
        top.append({
            "fcm_prototip": f"C{j}",
            "km_ekvivalent": p.km_ekvivalent.iloc[0],
            "arhetip": p.arhetip.iloc[0],
            "n_dom": int(p.n_dom.iloc[0]),
            "top3_I": "; ".join(f"{r.pokazatelj} ({r.I_jm:.2f})" for r in p.head(3).itertuples()),
            "top3_abs_v": "; ".join(f"{r.pokazatelj} ({r.abs_v_fcm:.2f})" for r in pv.head(3).itertuples()),
            "top1_isti": p.pokazatelj.iloc[0] == pv.pokazatelj.iloc[0],
            "top3_skup_isti": set(p.pokazatelj.head(3)) == set(pv.pokazatelj.head(3)),
            "omjer_I_prema_v_top1": float(rI[0] / pv.abs_v_fcm.iloc[0]),
            "dominantna_grupa": p.grupa.iloc[0],
        })
    top = pd.DataFrame(top)
    top.to_csv(OUT / "vaznost_top3.csv", index=False)

    # Udio "udaljenosti od globalnog prosjeka" po fizičkoj grupi: I_{j,G}^2 / sum_m I_{j,m}^2
    imp["I2"] = imp["I_jm"] ** 2
    grp = imp.groupby(["fcm_prototip", "arhetip", "grupa"])["I2"].sum().reset_index()
    grp["udio"] = grp["I2"] / grp.groupby("fcm_prototip")["I2"].transform("sum")
    grp["I_G"] = np.sqrt(grp["I2"])
    grp.drop(columns="I2").to_csv(OUT / "vaznost_po_grupi.csv", index=False, float_format="%.4f")

    # Offline ablacija dodjele: ukloni grupu iz udaljenosti, zadrži zaključane centre
    abl = []
    for g in ["privremeni upis (spill)", "repartition", "neravnomjernost", "GAC filter",
              "regionalna redukcija", "FDW dohvat"]:
        maska = np.array([GRUPA[k] != g for k in KOORD])
        d2g = kv_udaljenosti(Z[:, maska], C_FCM[:, maska])
        dom_g = fcm_pripadnosti(d2g).argmax(1)
        for j in range(6):
            sel = dom_f == j
            abl.append({"uklonjena_grupa": g, "fcm_prototip": f"C{j}",
                        "arhetip": km_naziv[str(FCM_U_KM[j])], "n_dom": int(sel.sum()),
                        "zadrzano_dom": int((dom_g[sel] == j).sum()),
                        "zadrzano_pct": float((dom_g[sel] == j).mean() * 100)})
        abl.append({"uklonjena_grupa": g, "fcm_prototip": "ukupno", "arhetip": "",
                    "n_dom": 1180, "zadrzano_dom": int((dom_g == dom_f).sum()),
                    "zadrzano_pct": float((dom_g == dom_f).mean() * 100)})
    abl = pd.DataFrame(abl)
    abl.to_csv(OUT / "ablacija_dodjele_po_grupi.csv", index=False, float_format="%.1f")

    # Korelacija I_jm i |v_jm|
    kor = float(np.corrcoef(imp.I_jm, imp.abs_v_fcm)[0, 1])
    rang_sp = float(pd.Series(imp.I_jm).rank().corr(pd.Series(imp.abs_v_fcm).rank()))
    omjer = (imp.I_jm / imp.abs_v_fcm.where(imp.abs_v_fcm > 0.05)).dropna()

    # ---------- 2. Indeksi valjanosti ----------
    val = []
    sil_tacke = {}
    for K in ["2", "4", "6", "8", "12", "16"]:
        for alg in ["km", "fcm"]:
            cen = np.array(fr8["by_K"][K][alg]["centers"])
            d2 = kv_udaljenosti(Z, cen)
            oz = d2.argmin(1) if alg == "km" else fcm_pripadnosti(d2).argmax(1)
            s, s_i = silhouette(Z, oz)
            if K == "6":
                sil_tacke[alg] = s_i
            fz, _ = fuzzy_indeksi(Z, cen)
            red = {
                "K": int(K), "algoritam": "K-means" if alg == "km" else "FCM (m=2)",
                "izvor_centara": "model_freeze_v1_1_zscore.json P_core_8D (zakljucano, bez ponovnog ucenja)",
                "sjeme": fr8["by_K"][K][alg]["seed"],
                "silhouette": s, "calinski_harabasz": calinski_harabasz(Z, oz),
                "davies_bouldin": davies_bouldin(Z, oz),
                "najmanji_klaster": int(np.bincount(oz, minlength=int(K)).min()),
                "prazni_klasteri": int((np.bincount(oz, minlength=int(K)) == 0).sum()),
            }
            red.update(fz)
            if alg == "fcm":
                ok(f"FCM K={K} J_2 = zakljucani objective", fz["J_m"], fr8["by_K"][K]["fcm"]["objective"], 1e-3)
            else:
                ok(f"KM K={K} SSE = zakljucani objective", float(d2.min(1).sum()), fr8["by_K"][K]["km"]["objective"], 1e-3)
            val.append(red)
    val = pd.DataFrame(val)
    val.to_csv(OUT / "valjanost_zakljucani_centri.csv", index=False, float_format="%.6f")

    # Silhouette vs. izraženost pripadnosti (K=6 FCM): mješovite putanje
    umax = U.max(1)
    bins = pd.cut(umax, [0, 0.5, 0.7, 0.9, 1.0001], right=False,
                  labels=["<0,5", "0,5-0,7", "0,7-0,9", ">=0,9"])
    sil_po_umax = (pd.DataFrame({"u_max": bins, "silhouette_fcm": sil_tacke["fcm"]})
                   .groupby("u_max", observed=False)["silhouette_fcm"].agg(["count", "mean"]).reset_index())
    sil_po_umax.to_csv(OUT / "silhouette_po_izrazenosti_pripadnosti.csv", index=False, float_format="%.4f")

    # FPC / PE po skupu (projekcija na zaključane FCM K=6 centre, bez ponovnog učenja)
    po_skupu = []
    for skup, df in putanje.groupby("skup", sort=False):
        Zs = (log_omjeri(df) - mu) / sd
        fz, us = fuzzy_indeksi(Zs, C_FCM)
        po_skupu.append({"skup": skup, "uloga": df["uloga"].iloc[0], "n": len(df),
                         "FPC": fz["FPC"], "FPC_normalizovan": fz["FPC_normalizovan"],
                         "PE_normalizovana": fz["PE_normalizovana"],
                         "max_pripadnost_medijan": fz["max_pripadnost_medijan"],
                         "udio_u_max_ispod_0_5": fz["udio_max_pripadnost_ispod_0_5"]})
    po_skupu = pd.DataFrame(po_skupu)
    po_skupu.to_csv(OUT / "fpc_po_skupu_projekcija.csv", index=False, float_format="%.4f")

    sweep = pd.read_csv(SWEEP)

    # ---------- 3. Okruženje ----------
    okruzenje = {
        "python_analiza": platform.python_version(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "ulazi_sha256": {str(p.relative_to(ROOT)): sha256(p) for p in
                         [EVAL / "putanje.csv", EVAL / "fiksirani_model.json", FREEZE, PROTO, SWEEP]},
    }

    rezultat = {
        "provjere_reprodukcije": provjere,
        "broj_provjera": len(provjere),
        "vaznost": {
            "korelacija_pearson_I_vs_abs_v_fcm": kor,
            "korelacija_spearman_I_vs_abs_v_fcm": rang_sp,
            "omjer_I_prema_abs_v_medijan": float(omjer.median()),
            "omjer_I_prema_abs_v_raspon": [float(omjer.min()), float(omjer.max())],
            "top1_isti_kao_abs_v": int(top.top1_isti.sum()),
            "top3_skup_isti_kao_abs_v": int(top.top3_skup_isti.sum()),
        },
        "silhouette_po_u_max_K6_fcm": sil_po_umax.to_dict(orient="records"),
        "sweep_path_clustering_v2": sweep[["k", "eligible", "fcm_silhouette", "kmeans_silhouette",
                                           "joint_silhouette"]].to_dict(orient="records"),
        "okruzenje": okruzenje,
    }
    (OUT / "rezultati.json").write_text(json.dumps(rezultat, indent=1, ensure_ascii=False, default=float),
                                        encoding="utf-8")

    # Kratki ispis
    pd.set_option("display.width", 200, "display.max_columns", 30)
    print(f"Reprodukcijske provjere: {len(provjere)}/{len(provjere)} OK")
    print("\nI_jm (z-prostor), FCM K=6:\n", sirok.round(2).rename(index=lambda c: f"{c} {km_naziv[str(FCM_U_KM[int(c[1])])]}"))
    print("\nTop-3:\n", top[["fcm_prototip", "arhetip", "top3_I", "top3_abs_v", "top1_isti", "top3_skup_isti"]].to_string())
    print(f"\nPearson(I,|v|)={kor:.3f}, Spearman={rang_sp:.3f}, medijan I/|v|={omjer.median():.3f}")
    print("\nAblacija dodjele (zadržano %):\n",
          abl.pivot(index="fcm_prototip", columns="uklonjena_grupa", values="zadrzano_pct").round(1))
    print("\nValjanost:\n", val[["K", "algoritam", "silhouette", "FPC", "FPC_normalizovan", "PE_normalizovana",
                                 "Xie_Beni", "calinski_harabasz", "davies_bouldin", "najmanji_klaster"]].round(4).to_string())
    print("\nSilhouette po u_max:\n", sil_po_umax)
    print("\nFPC po skupu:\n", po_skupu.round(3).to_string())
    print("\nGrupni udio I^2:\n", grp.pivot(index="fcm_prototip", columns="grupa", values="udio").round(3))


if __name__ == "__main__":
    sys.exit(main())
