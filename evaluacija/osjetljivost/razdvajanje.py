"""H1 po mehanizmu. Izbor parova ograničava se prije poređenja udaljenosti."""
from collections import defaultdict

import numpy as np

LABELS = ("agregacija", "razmjena", "upis_radni", "upis_koordinator")
METHODS = ("omjeri", "log", "sirovi", "vrijeme", "DRF", "tri_znaka")


def groups_for(pairs, labels, target):
    """Svaka kombinacija ostalih odgovora poredi se samo sa sobom."""
    grouped = defaultdict(lambda: [[], []])
    for kind, pairs_of_kind in enumerate(pairs):
        for i, j in pairs_of_kind:
            different = np.flatnonzero(labels[i] != labels[j])
            assert bool(len(different)) == bool(kind)
            if target is None:
                key = ()
            else:
                if kind and (len(different) != 1 or different[0] != target):
                    continue
                key = tuple(np.delete(labels[i], target))
            grouped[key][kind].append((i, j))
    return [(a, b) for a, b in grouped.values() if a and b]


def score(z, groups):
    # Direktno brojanje pogodaka i izjednačenja daje nezavisnu provjeru AUROC-a.
    points, comparisons = 0.0, 0
    for same, changed in groups:
        d0, d1 = [np.array([np.linalg.norm(z[a] - z[b]) for a, b in pairs])
                  for pairs in (same, changed)]
        points += (d1[:, None] > d0).sum() + 0.5 * (d1[:, None] == d0).sum()
        comparisons += len(d0) * len(d1)
    return points / comparisons


def evaluate(core, families, x, y, pairs, keep, case, scale):
    """Kolone vektora koje označavaju prisustvo čitaju se prije centriranja."""
    observed = (x["omjeri"][:, [7, 1, 3]] > 0).astype(float)
    assert np.array_equal(observed, y[:, 1:])
    out = []
    for family, block in sorted(pairs.items()):
        available = [[(a, b) for a, b in block[name] if keep[a] and keep[b]]
                     for name in ("P2", "P3")]
        if not all(available):
            continue
        train = keep & (families != family)
        z = {k: core.FrozenScaler(scale).fit(v[train]).transform(v) for k, v in x.items()}
        z["DRF"] = z["omjeri"][:, :1]
        z["tri_znaka"] = observed
        for target in [None, *range(4)]:
            groups = groups_for(available, y, target)
            if not groups:
                continue
            ids = {i for group in groups for pairs_in_group in group
                   for pair in pairs_in_group for i in pair}
            record = dict(uzorak=case, skala=scale, mehanizam="sve" if target is None else LABELS[target],
                          familija=family, putanje=len(ids), isti=sum(len(a) for a, b in groups),
                          razliciti=sum(len(b) for a, b in groups),
                          poredjenja=sum(len(a)*len(b) for a, b in groups))
            record.update({k: score(z[k], groups) for k in METHODS})
            out.append(record)
    return out
