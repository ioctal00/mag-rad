#!/usr/bin/env python3
"""Uporedi K-means i FCM nakon promjene skupa pokazatelja regionalne putanje."""
import argparse
from pathlib import Path

import numpy as np
from poredi import HERE, core, test, variants


def with_fdw_bytes(original):
    # Deveti omjer je definisan za izvorne snimke. Uz ponovljene lokalne
    # planove nema odgovarajućeg novog mjerenja bajtova s izvorne mreže.
    executions, paths, _ = core.load_inventory()
    rows = [core.extract_feature_vector(r, "P_core_9D")
            for r in core.aggregate_state_paths(executions, paths)
            if r["campaign_id"] in core.D1_DEV_CAMPAIGNS
            and core.extract_feature_vector(r, "P_core_8D") is not None]
    extended = np.asarray(rows, dtype=float)
    np.testing.assert_array_equal(extended[:, :8], original)
    assert np.isfinite(extended).all()
    return extended


def representations(source, matrix):
    yield "8D", matrix
    for j, feature in enumerate(test.FEATURES):
        yield "bez_" + feature, np.delete(matrix, j, axis=1)
    if source == "arhiva":
        yield "uz_B_po_redu", with_fdw_bytes(matrix)


def calculate(out):
    families, inputs, labels, missing, _ = test.load_data()
    matrices = variants(inputs, missing, HERE)
    keep = np.ones(len(families), dtype=bool)
    rows = []
    for source in ("arhiva", "sa_zadacima"):
        for name, x in representations(source, matrices[source]["omjeri"]):
            for scale in test.SCALES:
                # Svaki put se iznova određuju skale, centri i učestalosti na
                # ostalim familijama. Ista četiri obilježja ostaju cilj provjere.
                scores, n = test.mixed_scores(families, x, labels, keep, keep, scale)
                assert (len(scores), sum(n.values())) == (11, 201)
                diff = core.block_bootstrap_ci({f: s["FCM"] - s["KM"] for f, s in scores.items()})
                rows.append(dict(obracun=source, prikaz=name, skala=scale,
                                 putanje=sum(n.values()), familije=len(scores),
                                 FCM=float(np.mean([s["FCM"] for s in scores.values()])),
                                 KM=float(np.mean([s["KM"] for s in scores.values()])),
                                 razlika=diff["mean"], donja=diff["ci_lo"], gornja=diff["ci_hi"]))
            print(source, name, flush=True)
    test.save(out, "izbor.csv", rows)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("izlaz", type=Path, help="Novi direktorij za izbor.csv")
    args = parser.parse_args()
    args.izlaz.mkdir(exist_ok=False, parents=True)
    calculate(args.izlaz)
