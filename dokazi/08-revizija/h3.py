"""Prenos fiksiranog K=6 kataloga i osjetljivost fizičkog panela na prag."""
import argparse
import csv
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT/"benchmarks/reprezentacije-v1/cjevovod"))
from core_utils import fcm_membership, hard_assign


def features(df):
    return np.column_stack([np.log1p(df.W/df.R_g), np.log1p(df.T_w/df.W), np.log1p(df.T_w_max/df.W),
                            np.log1p(df.T_c/df.W), df.ISF_W, np.log1p(df.C/df.KfSf), df.R_f/df.C,
                            np.log1p(df.D_rep/df.W)])


def transfer(out, paths, model):
    targets = model["redoslijed_osobina"]
    dev = paths[paths.skup=="razvojni"]
    train_mean = dev[targets].mean().to_numpy()
    known = set(dev[targets].itertuples(index=False, name=None))
    c = model["standardizacija"]["omjeri_8D"]
    a_limit = model["uslov_A_najvise_udio_polazne"]
    b_limit = model["uslov_B_najvise_iznad_razvojne"]
    rows, family_rows, coverage, hybrids = [], [], [], []
    for name, cohort in paths.groupby("skup", sort=True):
        for signature, grp in cohort.groupby(targets, sort=True):
            coverage.append(dict(skup=name, **dict(zip(targets, signature)), putanja=len(grp),
                                 SQL_familija=grp.sql_familija.nunique(), stanja=grp.stanje.nunique(),
                                 poznat_u_D1=int(signature in known)))
        if name=="razvojni":
            continue
        known_mask = [t in known for t in cohort[targets].itertuples(index=False, name=None)]
        for subset, df in (("sve",cohort), ("poznati_potpisi",cohort[known_mask])):
            if df.empty:
                continue
            y = df[targets].to_numpy()
            z = (features(df)-c["sredina"])/c["devijacija"]
            direct = np.column_stack((df.D_rep>0, df.T_w>0, df.T_c>0))
            mismatches = (direct != y[:,1:]).sum(axis=0)
            const = ((y-train_mean)**2).mean(axis=1)
            n = df.sql_familija.nunique()
            draws = np.random.default_rng(2026).integers(n,size=(2000,n))
            for key, label in (("kmeans_K6","KM"), ("fcm_K6","FCM")):
                centers = np.array(model[key]["centri"])
                q = np.array(model["zakljucane_Q_za_provjeru"][key])
                probs = fcm_membership(z,centers,m=model["fcm_K6"]["m"])
                for rule, prediction in (("tvrdo",q[hard_assign(z,centers)]), ("meko",probs@q)):
                    method = label+" "+rule
                    oof = model["razvojna_unakrsna_greska_K6"][method]
                    mse = ((y-prediction)**2).mean(axis=1)
                    data = pd.DataFrame(dict(familija=df.sql_familija, mse=mse, polazna=const,
                                             A=mse-a_limit*const, B=mse-(oof+b_limit)))
                    means = data.groupby("familija", sort=True).mean()
                    vals = means.mean()
                    for fam, row in means.iterrows():
                        family_rows.append(dict(skup=name,podskup=subset,metoda=method,sql_familija=fam,**row.to_dict()))
                    row = dict(skup=name,podskup=subset,metoda=method,putanja=len(df),familija=n,
                               MSE=vals.mse,polazna=vals.polazna,razvojna_OOF=oof,
                               dobitak_posto=100*(1-vals.mse/vals.polazna),rast_MSE=vals.mse-oof,
                               A=vals.A,B=vals.B,prolazi_A=vals.A<=0,prolazi_B=vals.B<=0)
                    for metric in ("A","B"):
                        ci = np.quantile(means[metric].to_numpy()[draws].mean(axis=1),(.025,.975)) if n>1 else (None,None)
                        row[metric+"_donja"],row[metric+"_gornja"] = ci
                    rows.append(row)
                    if name=="nova logistika" and subset=="sve":
                        def macro(values):
                            return pd.Series(values,index=df.index).groupby(df.sql_familija).mean().mean()
                        constant_agg = (y[:,0]-train_mean[0])**2
                        learned_agg = (y[:,0]-prediction[:,0])**2
                        squared = (y[:,1:]-direct)**2
                        hybrids.append(dict(metoda=method,putanja=len(df),prevalencija_D1=train_mean[0],
                                            greske_tri_cilja=int(mismatches.sum()),
                                            MSE_tri_direktno=macro(squared.mean(axis=1)),
                                            MSE_cetiri_prototip=macro(mse),
                                            MSE_agregacija_konst=macro(constant_agg),
                                            MSE_agregacija_prototip=macro(learned_agg),
                                            MSE_tri_direktno_i_konst=macro((squared.sum(axis=1)+constant_agg)/4),
                                            MSE_tri_direktno_i_prototip=macro((squared.sum(axis=1)+learned_agg)/4)))
    sensitivity = []
    for row in rows:
        if row["podskup"] != "sve":
            continue
        for min_gain in (30, 40, 50):
            for max_growth in (0.04, 0.08, 0.12):
                pass_a = row["MSE"] <= (1 - min_gain / 100) * row["polazna"]
                pass_b = row["MSE"] <= row["razvojna_OOF"] + max_growth
                sensitivity.append(dict(skup=row["skup"], metoda=row["metoda"], putanja=row["putanja"],
                                        familija=row["familija"], trazeni_dobitak_posto=min_gain,
                                        dopusteni_rast_MSE=max_growth, prolazi_A=pass_a,
                                        prolazi_B=pass_b, prolazi_oba=pass_a and pass_b))
    pd.DataFrame(sensitivity).to_csv(out/"h3-osjetljivost-pragova.csv",index=False)
    for filename, data in [("h3-prenos",rows),("h3-familije",family_rows),("pokrivenost-potpisa",coverage),("h2-hibrid",hybrids)]:
        pd.DataFrame(data).to_csv(out/(filename+".csv"),index=False)


def physical(out):
    source = ROOT/"dokazi/05-h3-ponavljanje/h3-controlled-panel-v2/main-results/physical-comparisons.csv"
    df = pd.read_csv(source)
    cols = ["region_to_gac_row_fraction_symmetric_delta", "region_to_gac_payload_bytes_per_input_row_symmetric_delta",
            "gac_fanin_to_final_rows_ratio_symmetric_delta"]
    obs = df[["family","factor","before","after",*cols]].copy()
    obs["isti_operatori_i_redukcija"] = df.same_operators & df.same_reduction
    obs["ista_klasa_spilla"] = df.same_spill_class
    obs["isti_repartition"] = df.same_repartition
    obs["max_delta"] = obs[cols].abs().max(axis=1)
    if df[cols].isna().any().any():
        raise ValueError("Nedostaje fizički brojač")
    for threshold in (5,10,20):
        obs[f"prolazi_{threshold}"] = obs.isti_operatori_i_redukcija & obs.ista_klasa_spilla & obs.isti_repartition & (obs.max_delta <= threshold/100)
    if not np.array_equal(obs.prolazi_10,df.strict_physical_similarity):
        raise ValueError("Definicija nije reprodukovala izvorni prag od 10%")
    obs.to_csv(out/"h3-fizicki-prag.csv",index=False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=HERE/"rezultati")
    output = cli.parse_args().out
    source = ROOT/"evaluacija/podaci"
    transfer(output,pd.read_csv(source/"putanje.csv"),json.loads((source/"fiksirani_model.json").read_text()))
    physical(output)
