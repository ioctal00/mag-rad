#!/usr/bin/env python3
"""Kontrolni obračuni snimanja, TCP prijema i rasporeda Citusovih fragmenata."""
from collections import defaultdict
from pathlib import Path

import numpy as np

DOKAZI = Path(__file__).resolve().parents[2] / "dokazi"
TROSAK = DOKAZI / "11-dopunska-validacija/trosak-snimanja-v1"
MREZA = DOKAZI / "10-tpch-mreza"


def interval(groups, value):
    """Cijeli parovi s vraćanjem, uz isti broj parova iz svake serije."""
    rng = np.random.default_rng(2026)
    samples = []
    for group in groups:
        a, b = np.asarray(group).T
        d = value(a, b)
        samples.append(rng.choice(d, size=(10000, len(d))))
    medians = np.median(np.concatenate(samples, axis=1), axis=1)
    return np.quantile(medians, (0.025, 0.975))


def parovi(read):
    grouped = defaultdict(dict)
    for r in read(TROSAK / "izvrsenja.csv"):
        if r["par_u_obracunu"] != "1":
            continue
        key = (r["uslov"], r["upit"], r["par"])
        assert r["ispravno"] == "1" and r["snimanje"] not in grouped[key]
        grouped[key][r["snimanje"]] = float(r["trajanje_ms"])
    main = defaultdict(list)
    for (cluster, query, _), pair in sorted(grouped.items()):
        main[cluster, query].append((pair["ne"], pair["da"]))
    assert len(main) == 12 and all(len(g) == 8 for g in main.values())

    extra = defaultdict(list)
    folder = TROSAK / "dopunski-parovi"
    extra["A", "3"].append([(float(r["bez_ms"]), float(r["sa_ms"]))
                            for r in read(folder / "upit3-parovi/parovi.csv")])
    for name in ("upit4-dva-jezgra", "upit4-isti-raspored"):
        blocks = defaultdict(dict)
        for r in read(folder / name / "po-izvrsenju.csv"):
            block = blocks[r["blok"]]
            assert r["nacin"] not in block
            block[r["nacin"]] = 1000 * float(r["trajanje_s"])
        extra["B", "4"].append([(d["obicno"], d["sa"]) for d in blocks.values()])
    assert [len(x) for g in extra.values() for x in g] == [20, 12, 12]
    rows = []
    for (cluster, query), base in sorted(main.items()):
        groups = [base, *extra[cluster, query]]
        variants = [("glavna", [base])]
        if len(groups) > 1:
            variants += [(f"dopuna_{i}", [part]) for i, part in enumerate(groups[1:], 1)]
            variants += [("zajedno", groups)]
        for name, parts in variants:
            a, b = np.concatenate(parts, axis=0).T
            record = dict(uslov=cluster, upit=query, serija=name, parovi=len(a),
                          bez_ms=np.median(a), sa_ms=np.median(b),
                          duze=int((b > a).sum()))
            for unit, fun in (("ms", lambda u, v: v - u), ("posto", lambda u, v: 100 * (v/u - 1))):
                low, high = interval(parts, fun)
                record["medijan_" + unit] = np.median(fun(a, b))
                record["donja_" + unit] = low
                record["gornja_" + unit] = high
            rows.append(record)
    return rows


def mreza(read):
    # Poredi se samo dolazni smjer na GAC-u, po jednom za svaku od tri veze.
    top = {r["step"]: r for r in read(MREZA / "slojevi.csv")
           if r["group"] == "coord_gac" and r["window"] == "sql"}
    traces = {r["step"]: r for r in read(MREZA / "citracer-mjere.csv")
              if r["phase"] == "600s-network" and r["trace_sha256"]}
    rows = []
    for r in read(MREZA / "gac-tcp-info.csv"):
        if r["gac_socket_coverage"] != "complete":
            continue
        key = r["step"]
        edge = top[key]
        rx, branches = int(r["gac_socket_rx_bytes"]), int(r["raw_fdw_branch_bytes"])
        if key in traces:
            assert branches == float(traces[key]["fdw_tcp_received_bytes"])
        estimate = int(edge["tx_bytes_max"]) - 52 * int(edge["tx_packets_max"])
        status = ("neusaglašeno" if branches > rx else
                  "nepripisano" if branches < rx else "jednak zbir")
        rows.append(dict(izvrsenje=key, potpun_trag=int(key in traces),
                         trajanje_s=float(edge["seconds"]), gornja_procjena_B=estimate,
                         prijem_B=rx, razlika_posto=100 * (rx/estimate - 1),
                         grane_B=branches, visak_B=branches - rx, provjera=status))
    complete = [r for r in rows if r["potpun_trag"]]
    longer = [r for r in complete if r["trajanje_s"] >= 4]
    assert (len(rows), len(complete), len(longer)) == (36, 34, 24)
    assert max(abs(r["razlika_posto"]) for r in longer) < 0.05
    assert [r["visak_B"] for r in complete if r["visak_B"]] == [229804, 229804]
    return rows


def fragmenti(read):
    dist = defaultdict(lambda: {"lokalno_B": 0, "drugi_radni_B": 0, "koordinator_B": 0})
    for row in read(DOKAZI / "08-revizija/ulazi/h4-batchevi.csv"):
        a, b = row["izvor"], row["odrediste"]
        assert "-worker-" in a and ("-worker-" in b or "-coord-" in b)
        kind = "lokalno_B" if a == b else "drugi_radni_B" if "-worker-" in b else "koordinator_B"
        dist[row["par"], row["ponavljanje"]][kind] += int(row["materijalizovani_B"])
    rows = []
    for ref in read(DOKAZI / "08-revizija/rezultati/h4-pet-spajanja.csv"):
        p, rep = ref["par"], ref["ponavljanje"]
        values = dist[p, rep]
        assert sum(values.values()) == int(ref["svi_materijalizovani_B"])
        assert values["drugi_radni_B"] + values["koordinator_B"] == int(ref["sve_drugom_cvoru_B"])
        rows.append(dict(par=p, ponavljanje=rep, ukupno_B=sum(values.values()), **values))
    assert len(rows) == len(dist) == 10
    return rows
