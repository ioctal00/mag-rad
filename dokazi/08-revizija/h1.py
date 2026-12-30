"""Rekonstrukcija H1 za fiksni razvojni presjek, promjenom isključivo ključa okruženja."""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
REP = HERE.parents[1] / "benchmarks/reprezentacije-v1"
sys.path.insert(0, str(REP / "cjevovod"))
import run_h1_offline as h1

METHODS = {"vrijeme":"B0_time_fdw", "sirovi":"B1_match_8D", "log":"B2_match_8D", "omjeri":"B3_match_8D"}
SCALERS = {"z-standardizacija":"zscore", "medijan/IQR":"median_iqr"}


def write(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def run(out):
    ex, raw, manifest = h1.load_inventory()
    old_ex, _, old_manifest = h1.load_inventory(historical=True)
    if manifest != old_manifest:
        raise ValueError("Revizija koristi isti manifest intervencija kao izvorna analiza.")
    dev = [r for r in h1.aggregate_state_paths(ex, raw) if r["campaign_id"] in h1.D1_DEV_CAMPAIGNS]
    common = [r for r in dev if h1.extract_feature_vector(r,"P_core_8D") is not None]
    ids = {r["state_path_id"] for r in common}
    env = {r["state_id"]:r for r in ex if r["campaign_id"]=="corpus"}
    frozen_file = REP.parents[1] / "dokazi/06-reprezentacije-v1/rezultati_offline/h3_verdict_audit_v1_0_and_v1_1.json"
    frozen = json.loads(frozen_file.read_text())["h1_common_intersection_audit"]
    counts = {}
    long, short, notebook, notebook_summary = [], [], [], []
    notebook_names = {"omjeri":"8D omjeri", "log":"8D log", "sirovi":"8D sirovi", "vrijeme":"vrijeme"}
    for mode in ("izvorno", "ispravljeno", "puni_WAN", "samo_manifest"):
        historical = mode == "izvorno"
        pairs = h1.build_state_path_pairs(dev, manifest, set(h1.D1_DEV_CAMPAIGNS),
                                          executions=old_ex if historical else ex,
                                          full_wan=mode=="puni_WAN", historical=historical)
        pairs = [p for p in pairs if p["a"]["state_path_id"] in ids and p["b"]["state_path_id"] in ids
                 and (mode!="samo_manifest" or p["pair_kind"]!="within_family_cartesian")]
        families = sorted({r["semantic_sql_family"] for r in common})
        family_counts = {f: dict(Counter(p["cat"] for p in pairs if p["family"]==f)) for f in families}
        counts[mode] = dict(kategorije=dict(Counter(p["cat"] for p in pairs)), familije=family_counts)
        if historical:
            selected = [p for p in pairs if p["campaign"]=="corpus" and p["cat"]=="P3"
                        and p["pair_kind"]=="within_family_cartesian" and family_counts[p["family"]].get("P2")]
            audit = []
            for pair in selected:
                a, b = (env[pair[k]["state_id"]] for k in ("a", "b"))
                audit.append(dict(familija=pair["family"], putanja_a=pair["a"]["state_path_id"],
                                  putanja_b=pair["b"]["state_path_id"], obim_a=a["data_scale"], obim_b=b["data_scale"],
                                  kasnjenje_a=a["wan_delay_profile"], kasnjenje_b=b["wan_delay_profile"]))
            write(out/"h1-izvorni-P3.csv", audit)
        for label, scaler in SCALERS.items():
            results = {name:h1.evaluate_representation_e1(common,pairs,[],rep,scaler_mode=scaler)
                       for name,rep in METHODS.items()}
            ratios = results["omjeri"]["per_family_P2_vs_P3"]
            for name, res in results.items():
                by = res["per_family_P2_vs_P3"]
                if by.keys()!=ratios.keys():
                    raise ValueError("Različit obuhvat metoda unutar poređenja")
                score = h1.block_bootstrap_ci(dict(sorted(by.items())))
                if historical:
                    ref = frozen["strict_common_1180_results"][scaler]["summary"][METHODS[name]]["P2_vs_P3"]
                    if any(not math.isclose(score[k], ref[k], abs_tol=1e-12) for k in score):
                        raise ValueError(f"Izvorni obračun odstupa od arhive za {scaler}/{name}")
                delta = h1.block_bootstrap_ci({f:ratios[f]-by[f] for f in sorted(by)})
                short.append(dict(varijanta=mode, standardizacija=label, prikaz=name, familija=score["n_families"],
                                  AUROC=score["mean"], donja=score["ci_lo"], gornja=score["ci_hi"],
                                  omjeri_minus_prikaz=delta["mean"], razlika_donja=delta["ci_lo"], razlika_gornja=delta["ci_hi"],
                                  medijanski_pomak_obim=res["factor_medians"].get("P2:data_scale",{}).get("med")))
                notebook_scale = label if scaler=="zscore" else "izvorna (medijan i IQR)"
                if mode=="ispravljeno":
                    drift = short[-1]["medijanski_pomak_obim"]
                    notebook_summary.append(dict(standardizacija=notebook_scale,vrsta="prikaz",naziv=notebook_names[name],
                        putanja=len(common),familija=score["n_families"],vrijednost=score["mean"],
                        interval_od=score["ci_lo"],interval_do=score["ci_hi"],pomak_pri_rastu_obima=drift,
                        bolji="",jednak="",losiji=""))
                    if name!="omjeri":
                        paired=h1.paired_family_delta(results["omjeri"],res)
                        notebook_summary.append(dict(standardizacija=notebook_scale,vrsta="razlika",
                            naziv="8D omjeri minus "+notebook_names[name],putanja=len(common),familija=score["n_families"],
                            vrijednost=delta["mean"],interval_od=delta["ci_lo"],interval_do=delta["ci_hi"],
                            pomak_pri_rastu_obima="",bolji=paired["wins_a"],jednak=paired["ties"],losiji=paired["wins_b"]))
                for f, val in sorted(by.items()):
                    row = dict(standardizacija=label,prikaz=name,sql_familija=f,tacno_poredani_parovi=val)
                    long.append(dict(varijanta=mode, **row))
                    if mode=="ispravljeno":
                        notebook.append(dict(row,standardizacija=notebook_scale,prikaz=notebook_names[name]))
    # Zajedničke familije razdvajaju reklasifikaciju parova od ulaska novih familija.
    matched = []
    for label in SCALERS:
        for method in METHODS:
            subset = [r for r in long if r["standardizacija"] == label and r["prikaz"] == method]
            scores = {mode: {r["sql_familija"]: r["tacno_poredani_parovi"] for r in subset if r["varijanta"] == mode}
                      for mode in ("izvorno", "ispravljeno")}
            old, revised = scores["izvorno"], scores["ispravljeno"]
            shared = sorted(old.keys() & revised.keys())
            diff = h1.block_bootstrap_ci({f: revised[f] - old[f] for f in shared})
            added = sorted(revised.keys() - old.keys())
            matched.append(dict(standardizacija=label, prikaz=method, obostrane_familije=len(shared),
                                ranije=sum(old[f] for f in shared)/len(shared),
                                sada=sum(revised[f] for f in shared)/len(shared),
                                razlika=diff["mean"], donja=diff["ci_lo"], gornja=diff["ci_hi"],
                                nove_familije=len(added),
                                prosjek_novih=sum(revised[f] for f in added)/len(added) if added else None))
    write(out/"h1-iste-familije.csv", matched)
    write(out/"h1-auroc.csv", short)
    write(out/"h1-familije.csv", long)
    write(out/"h1-razvojni-poredak-parova.csv", notebook)
    write(out/"h1-zakljucani-test.csv", sorted(notebook_summary,key=lambda r:(r["standardizacija"]!="z-standardizacija",r["vrsta"])))
    flow = []
    for camp in h1.D1_DEV_CAMPAIGNS:
        dev_c = [r for r in dev if r["campaign_id"]==camp]
        valid = [r for r in common if r["campaign_id"]==camp]
        flow.append(dict(kampanja=camp,snimaka=sum(r["campaign_id"]==camp for r in ex),
                         sirovih_putanja=sum(r["campaign_id"]==camp for r in raw),
                         kanonskih=len(dev_c),upotrebljivih=len(valid),
                         SQL_familija=len({r["semantic_sql_family"] for r in dev_c})))
    write(out/"tok-korpusa.csv", flow)
    write(out/"h1-iskljucene-putanje.csv", [{k:r[k] for k in ("state_path_id","semantic_sql_family","W","R_g","C","p_core_8d_status")}
                                          for r in dev if r["state_path_id"] not in ids])
    (out/"h1-broj-parova.json").write_text(json.dumps(counts, indent=2, sort_keys=True)+"\n")


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=HERE/"rezultati")
    run(cli.parse_args().out)
