"""Ponovi provjeru rasporeda zadataka i primjere s memorijom, putanjama i grupisanjem."""
import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PANEL = ROOT / "dokazi/12-makro-profil-i-prenos/h1-mikro-panel/sazetak.json"
SERIJE = ("memorija_ha_mix_zapis_p16_m64k", "memorija_ha_mix_zapis_p16_s1m_h32m")
PUTANJE_PO_CVORU = (
    "corpus:shard-009:shard-009-cond-3665f3be9513887f2f2f:eu:b0",
    "corpus:shard-008:shard-008-cond-018a3f8927bda01deb65:eu:b0",
)
PRIMJER = "corpus:shard-001:shard-001-cond-990c6ca8aaae6b9b617b:eu:b0"
MEHANIZMI = {
    "regional_agg_present": "Regionalna agregacija",
    "repartition_present": "Repartition razmjena",
    "worker_spill_present": "Disk spill radnih čvorova",
    "regional_spill_present": "Disk spill koordinatora",
}


def raspored_zadataka():
    """Aktivni procesi Citusa na koordinatoru u trenutku uzorkovanja."""
    folder = HERE / "raspored-zadataka"
    print("Odjeljak 6.2.2. Najveći istovremeno zabilježeni broj procesa za zadatke")
    for name, expected in (("obicno", 0), ("raspored", 4), ("sa", 4)):
        data = json.loads((folder / f"proba-{name}.json").read_text(encoding="utf-8"))
        # Drugi broj obuhvata sve aktivne procese citus_internal na koordinatoru.
        active = [int(counts.split("|")[1]) for _, counts in data["uzorci"]]
        if not data["ispravno"] or not active or max(active) != expected:
            raise ValueError(f"Provjeri rezultat i uzorke za način izvršavanja {name}")
        print(f"{name}: maksimum {max(active)}, broj očitanja {len(active)}")


def snimci():
    panel = json.loads(PANEL.read_text(encoding="utf-8"))["episodes"]
    return {s: panel[s]["runs"] for s in SERIJE}


def iz_traga(folder, run):
    from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
    from citracer.analysis.coordinator_accounting import build_coordinator_ledger

    src = folder / Path(run["macro"]).parent
    raw = (src / "trace.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != run["trace_sha256"]:
        raise ValueError(f"Pogrešan trag u {src.name}")
    doc = json.loads(raw)
    boundaries = build_typed_boundary_ledger(doc)
    regions = build_coordinator_ledger(doc, boundaries)["by_region"]
    for reg in sorted(regions):
        roots = regions[reg]["coordinator_plan_root_resources"]
        total = roots["temp_written_blocks"]
        if total["coverage_status"] != "complete":
            raise ValueError(f"Nepotpun obračun u {src.name}, {reg}")
        parts = roots["components"]
        names = ("outer_plans", "internal_stages", "local_tasks")
        values = [parts[k]["temp_written_blocks"]["value"] if parts[k]["statement_count"] else 0
                  for k in names]
        if any(v is None or v < 0 or int(v) != v for v in values) or sum(values) != total["value"]:
            raise ValueError(f"Neusaglašeni upisi u {src.name}, {reg}")
        branch, = [r for r in boundaries["records"]
                   if r["boundary_kind"] == "region_to_gac" and r["region"] == reg]
        received = branch["dimensions"]["bytes"]
        if received["coverage_status"] != "complete":
            raise ValueError(f"Nepotpun prijem u {src.name}, {reg}")
        yield (run["trace_sha256"], reg, *map(int, values), int(received["value"]))


def memorija(runs):
    with (HERE / "memorija-gac.csv").open(encoding="utf-8", newline="") as data:
        rows = {(r["trag"], r["region"]): r for r in csv.DictReader(data)}
    answers = set()
    print("Odjeljak 7.5. Medijani tri izvršenja, količine u MB i vremena u ms")
    print("Postavka  GAC  lokalno  korijen  koordinatori  radni čvorovi  udio US (%)")
    for name, series in runs.items():
        samples = []
        for run in series:
            answers.add(run["data_projection_sha256"])
            m = run["metrics"]
            eu, us = (rows.pop((run["trace_sha256"], r)) for r in ("eu", "us"))
            outer = sum(int(r[k]) for r in (eu, us) for k in ("vanjski", "zadaci"))
            tc = outer + int(eu["priprema"]) + int(us["priprema"])
            if outer != m["F5.coordinators"] or int(eu["B"]) + int(us["B"]) != m["F4.total"]:
                raise ValueError(f"Neslaganje s izvorom {run['run_id']}")
            mb = 8192 / 1_000_000
            samples.append((m["F5.gac"] * mb, m["F6.local.ms"], m["F6.root"],
                            tc * mb, m["F5.workers"] * mb, 100 * int(us["B"]) / m["F4.total"]))
        print(name.split("p16_")[1], *(f"{median(col):.4f}" for col in zip(*samples)))
    print("Slika 33. Izvršenje sa srednjim trajanjem korijena, vremena u ms")
    print("Postavka  korijen  GAC  FDW čekanje  EU  US  udio EU (%)")
    for name, series in runs.items():
        m = sorted((r["metrics"] for r in series), key=lambda m: m["F6.root"])[1]
        wait = m["F6.rest:eu.ms"] + m["F6.rest:us.ms"]
        eu = m["F6.regional:eu.ms"]
        times = (m["F6.root"], m["F6.local.ms"], wait, eu, m["F6.regional:us.ms"])
        print(name.split("p16_")[1], *(f"{v:.3f}" for v in times), f"{100 * eu / times[0]:.1f}")
    if rows or len(answers) != 1:
        raise ValueError("Višak očitanja ili različiti rezultati upita")


def grupe():
    sys.path.insert(0, str(HERE / "osjetljivost"))
    from ponovi import core, np, prenos, fit_predict, SCALES

    executions, paths, _ = core.load_inventory()
    records = [r for r in core.aggregate_state_paths(executions, paths)
               if r["campaign_id"] in core.D1_DEV_CAMPAIGNS
               and core.extract_feature_vector(r, "P_core_8D") is not None]
    x = np.array([core.extract_feature_vector(r, "P_core_8D") for r in records])
    y = np.array([r["core_bits"] for r in records], dtype=float)
    print("Odjeljak 9.2. Podudarnost oznaka s očitanjima na razvojnim putanjama")
    for label, feature in (("repartition_present", "D_rep_over_W"),
                           ("worker_spill_present", "Tw_over_W"),
                           ("regional_spill_present", "Tc_over_W")):
        flags = y[:, core.CORE_TARGETS.index(label)]
        observed = np.array([r[feature] > 0 for r in records])
        matches = np.count_nonzero(observed == flags)
        print(MEHANIZMI[label], matches, "od", len(records))
        if matches != len(records):
            raise ValueError(f"Očitanje {feature} ne odgovara oznaci {label} na svim putanjama")

    index = {r["state_path_id"]: j for j, r in enumerate(records)}
    a, b = (index[path] for path in PUTANJE_PO_CVORU)
    print("Odjeljak 9.1. Dvije EU putanje iz iste SQL familije")
    for j in (a, b):
        r = records[j]
        print(f"{r['max_worker_host']} je emitovao {r['W_max_worker_rows']:g} od {r['W']:g} baznih redova.")
    print("Broj jednakih pokazatelja", np.count_nonzero(x[a] == x[b]), "od", x.shape[1])

    frozen = json.loads((HERE / "podaci/fiksirani_model.json").read_text(encoding="utf-8"))
    scale = frozen["standardizacija"]["omjeri_8D"]
    z = (x - np.array(scale["sredina"])) / np.array(scale["devijacija"])
    u = core.fcm_membership(z, np.array(frozen["fcm_K6"]["centri"]))
    print("Tabela 15. Broj putanja, medijan najveće pripadnosti i broj po mehanizmu")
    print(*frozen["redoslijed_osobina"])
    for k in range(u.shape[1]):
        take = u.argmax(axis=1) == k
        print(k, take.sum(), f"{np.median(u[take, k]):.7f}", *y[take].sum(axis=0).astype(int))
    print("Podudarne dodjele", prenos.podudarnost(core, z, frozen), "od", len(records))

    # U izvornim jedinicama, redom od GAC-a prema radnim čvorovima.
    fields = ("fdw_visit_cap", "fdw_local_rej", "DRF", "Tc_over_W",
              "Tw_over_W", "Tw_max_over_W", "ISF_W", "D_rep_over_W")
    raw = np.array([[r[k] for k in fields] for r in records])
    raw[:, :2] *= 100
    i = index[PRIMJER]
    print("Slika 37 i Tabela 14. EU putanja", PRIMJER)
    print("  pregledi/kapacitet (%)  odbačeno (%)  DRF  koordinator  radni čvorovi  najveći upis  ISF  razmjena")
    print("EU", *raw[i].round(4))
    print("Slika 41. Medijani po dominantnoj grupi, redoslijedom kolona na slici")
    dominant = u.argmax(axis=1)
    for k in (0, 5, 4, 1, 2, 3):
        group = raw[dominant == k]
        print(f"centar {k}, n={len(group)}", *np.median(group, axis=0).round(4))

    # U ovom koraku skaliranje i učenje ne koriste izdvojenu SQL familiju.
    family = records[i]["semantic_sql_family"]
    train = np.array([r["semantic_sql_family"] != family for r in records])
    exchange = core.CORE_TARGETS.index("repartition_present")
    print("Tabela 16. Izdvojena familija", family)
    for scale in SCALES:
        scaler = core.FrozenScaler(scale).fit(x[train])
        learn, query = scaler.transform(x[train]), scaler.transform(x[[i]])
        km, _ = core.fit_kmeans(learn, 6, seeds=core.SEEDS)
        group = core.hard_assign(learn, km) == core.hard_assign(query, km)[0]
        print(scale, "razmjena u grupi K-meansa", int(y[train][group, exchange].sum()), "od", group.sum())
        result = fit_predict(learn, y[train], query, 6)
        km_pred, fcm_pred = result["KM"][0], result["FCM"][0]
        print(f"{'Mehanizam':<28} {'U tragu':>8} {'K-means':>9} {'FCM':>9}")
        for j, key in enumerate(core.CORE_TARGETS):
            print(f"{MEHANIZMI[key]:<28} {y[i, j]:8.0f} {km_pred[j]:9.5f} {fcm_pred[j]:9.5f}")
        errors = np.mean((np.stack((km_pred, fcm_pred)) - y[i]) ** 2, axis=1)
        print(f"{'Greška opisa putanje (MSE)':<37} {errors[0]:9.5f} {errors[1]:9.5f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tragovi", type=Path, help="Direktorij sa runs/. Ispisuje CSV iz šest tragova.")
    args = parser.parse_args()
    runs = snimci()
    if args.tragovi:
        sys.path.insert(0, str(ROOT / "citracer/src"))
        out = csv.writer(sys.stdout, lineterminator="\n")
        out.writerow(("trag", "region", "vanjski", "priprema", "zadaci", "B"))
        for series in runs.values():
            for run in series:
                out.writerows(iz_traga(args.tragovi, run))
    else:
        raspored_zadataka()
        memorija(runs)
        grupe()
