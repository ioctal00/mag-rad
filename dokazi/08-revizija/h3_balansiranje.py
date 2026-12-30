"""Naknadna kontrola sastava treninga pri prenosu na logistiku. K=6 je fiksan."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from h2 import PODUZORCI, core, razvojni_podaci
from h3 import HERE, ROOT, features


def run(out):
    x, y, _ = razvojni_podaci()
    paths = pd.read_csv(ROOT/"evaluacija/podaci/putanje.csv")
    model = json.loads((ROOT/"evaluacija/podaci/fiksirani_model.json").read_text())
    test = paths[paths.skup=="nova logistika"]
    target = test[model["redoslijed_osobina"]].to_numpy()
    xt = features(test)
    neg, pos = (np.flatnonzero(y[:,3]==v) for v in (0,1))
    n = min(len(neg),len(pos))
    samples = [("puni",0,np.arange(len(y)))]
    for seed in PODUZORCI:
        # Izbor indeksa zavisi isključivo od razvojnog skupa i fiksnog sjemena.
        rng0 = np.random.default_rng([seed,0])
        rng1 = np.random.default_rng([seed,1])
        samples.append(("prirodni",seed,np.sort(rng0.choice(len(y),2*n,replace=False))))
        balanced = np.concatenate([rng1.choice(a,n,replace=False) for a in (neg,pos)])
        samples.append(("balansirani",seed,np.sort(balanced)))
    rows = []
    for sample, seed, ix in samples:
        sc = core.FrozenScaler("zscore").fit(x[ix])
        z, zt = sc.transform(x[ix]), sc.transform(xt)
        for label, family, fit in (("KM","km",core.fit_kmeans), ("FCM","fcm",core.fit_fcm)):
            centers,_ = fit(z,6)
            q,_ = core.fit_prototype_profiles(z,y[ix],centers,method_family=family)
            u = core.fcm_membership(zt,centers)
            for rule,pred in (("tvrdo",q[core.hard_assign(zt,centers)]),("meko",u@q)):
                loss = pd.DataFrame((target-pred)**2,columns=model["redoslijed_osobina"])
                loss["sql_familija"] = test.sql_familija.to_numpy()
                for fam, scores in loss.groupby("sql_familija").mean().iterrows():
                    rows.append(dict(uzorak=sample,sjeme=seed,broj_ucenje=len(ix),
                                     udio_spill_koord=y[ix,3].mean(),metoda=label+" "+rule,
                                     sql_familija=fam,MSE=scores.mean(),**scores.to_dict()))
                if sample == "puni":
                    key = "kmeans_K6" if family=="km" else "fcm_K6"
                    np.testing.assert_allclose(centers,model[key]["centri"],rtol=0,atol=1e-8)
                    np.testing.assert_allclose(q,model["zakljucane_Q_za_provjeru"][key],rtol=0,atol=1e-8)
    df = pd.DataFrame(rows)
    df.to_csv(out/"h3-balansiranje-familije.csv",index=False)
    cells = df.groupby(["metoda","sql_familija","uzorak"],sort=True).MSE.mean().unstack()
    summary = []
    for method, grp in cells.groupby(level="metoda"):
        deltas = grp.balansirani-grp.prirodni
        ci = core.block_bootstrap_ci(deltas.to_dict())
        summary.append(dict(metoda=method,puni=grp.puni.mean(),prirodni_n434=grp.prirodni.mean(),
                            balansirani_n434=grp.balansirani.mean(),balansirani_minus_prirodni=ci["mean"],
                            donja=ci["ci_lo"],gornja=ci["ci_hi"],broj_familija=ci["n_families"]))
    pd.DataFrame(summary).to_csv(out/"h3-balansiranje.csv",index=False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=HERE/"rezultati")
    run(cli.parse_args().out)
