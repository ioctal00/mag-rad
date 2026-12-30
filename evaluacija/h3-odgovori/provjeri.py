"""Dodatna analiza makro-profila iz tri eksperimentalna panela za H3. Python 3.11+, bez baze i dodatnih paketa."""

import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "izvori"
if not DATA.is_dir():
    DATA = ROOT.parents[1] / "dokazi/12-makro-profil-i-prenos"
DIRECTORIES = {"S": "h3-makro-panel-s0-s5", "L": "h3-logistika-faktorski", "W": "h3-wan-prenos"}
REPORTS = {
    "S": [("Događaji", "gac_fanin", "regional_aggregate")],
    "L": [(f"Q{i:02}", f"q{i:02}_detail", f"q{i:02}_partial") for i in range(1, 7)],
    "W": [("Q01", "log_q01_detail", "log_q01_partial")],
}
CHANGES = {
    "obim": [("S0", "S3"), ("L0", "L2"), ("L0", "L3")],
    "udio EU": [("S0", "S2"), ("L0", "L1"), ("L2", "L4")],
    "WAN": [("S0", "S1"), ("L4", "L5"), ("W0", "W60")],
}


def check(condition, details):
    if not condition:
        raise ValueError(details)


def coordinator_writes(runs):
    """Stariji izvoz zbraja vanjski plan i lokalne zadatke, bez pripreme."""
    counts = defaultdict(dict)
    with (ROOT / "koordinatori.csv").open(encoding="utf8", newline="") as f:
        for c in csv.DictReader(f):
            by_region = counts[c["panel"], c["seq"]]
            check(c["region"] not in by_region, c)
            check(all(int(c[k]) >= 0 for k in ("vanjski", "zadaci", "priprema")), c)
            by_region[c["region"]] = c
    for (state, query), rows in runs.items():
        regions = {"eu", "us", "apac"} if query.startswith("tpch_") else {"eu", "us"}
        for r in rows:
            key = (state[0], r["seq"])
            entries = counts.pop(key)
            check(set(entries) == regions, key)
            exported = 0
            total = 0
            for region, c in entries.items():
                old = int(c["vanjski"]) + int(c["zadaci"])
                full = old + int(c["priprema"])
                field = f"T_c_{region}"
                if field in r:
                    check(old == int(r[field]), (key, field))
                    r[field] = str(full)
                exported += old
                total += full
            check(exported == int(r["T_c"]), (key, "T_c"))
            r["T_c"] = str(total)
    check(not counts, "nepovezani obračuni koordinatora")


def load_runs():
    for line in (ROOT / "ULAZI.sha256").read_text(encoding="utf8").splitlines():
        digest, name = line.split("  ", 1)
        file = DATA / name[7:] if name.startswith("izvori/") else ROOT / name
        check(hashlib.sha256(file.read_bytes()).hexdigest() == digest, name)
    runs = defaultdict(list)
    for panel, dirname in DIRECTORIES.items():
        directory = DATA / dirname
        protocol = json.loads((directory / "protocol.json").read_text(encoding="utf8"))
        if panel == "W":
            for q in protocol["queries"]:
                if q["schema"] == "logistika":
                    sql = (ROOT / "sql" / (q["id"] + ".sql")).read_bytes()
                    check(hashlib.sha256(sql).hexdigest() == q["sql_sha256"], q["id"])
        with (directory / "runs-profile.csv").open(encoding="utf8", newline="") as f:
            for r in csv.DictReader(f):
                if r["phase"] != "measured":
                    continue
                query = r.get("query_id", r.get("family"))
                check(r["state"][0] == panel, r["state"])
                runs[r["state"], query].append(r)
    coordinator_writes(runs)
    return runs


def order(a, b):
    if max(b) < min(a):
        return "manje"
    if min(b) > max(a):
        return "više"
    if len(set(a + b)) == 1:
        return "jednako"
    return "neodlučeno"


def metrics(rows, partial):
    values = defaultdict(list)
    for r in rows:
        check(
            r["valid"] == r["time_valid"] == r.get("complete", "true") == "true"
            and int(r["queue_loss"]) == 0
            and r["result_sha256"],
            r["seq"],
        )
        ops = r.get("ops_sig", r.get("op_set"))
        check("gac_operator:Aggregate" in ops and ("regional_operator:Aggregate" in ops) == partial, r["seq"])
        t = float(r["t_kor"])
        rest = float(r["t_ost"])
        check(t > 0 and isclose(t, rest + float(r["t_reg"]) + float(r["t_lok"]), abs_tol=1e-5), r["seq"])
        pct = 100 * rest / t
        recorded = float(r["u_ost_pct"]) if "u_ost_pct" in r else 100 * float(r["u_ost"])
        check(isclose(pct, recorded, abs_tol=1e-6), r["seq"])
        values["u_ost_pct"].append(pct)
        for key in ("Kf", "t_ost", "t_kor", "client_ms", "T_w"):
            values[key].append(float(r[key]))
    return values


def evaluate(runs):
    pairs, outputs, used = {}, [], set()
    for panel, reports in REPORTS.items():
        for name, d, p in reports:
            for s in sorted({s for s, q in runs if s[0] == panel}):
                if s == "L5" and name not in ("Q01", "Q03"):
                    continue
                a, b = runs[s, d], runs[s, p]
                n = 5 if panel == "S" else 3
                for group in (a, b):
                    check(sorted(int(r["rep"]) for r in group) == list(range(1, n + 1)), (s, name))
                check(len({(r["result_sha256"], r["result_row_count"]) for r in a + b}) == 1, (s, name))
                used.update([(s, d), (s, p)])
                x, y = metrics(a, False), metrics(b, True)
                result = {
                    "izvjestaj": name,
                    "stanje": s,
                    "sql_D": d,
                    "sql_P": p,
                    "seq_D": " ".join(r["seq"] for r in a),
                    "seq_P": " ".join(r["seq"] for r in b),
                    "ponavljanja": n,
                }
                for k in x:
                    result[k + "_D"] = round(median(x[k]), 5)
                    result[k + "_P"] = round(median(y[k]), 5)
                    result[k + "_ishod"] = order(x[k], y[k])
                result["obrazac"] = (
                    "da"
                    if all(result[k + "_ishod"] == "manje" for k in ("Kf", "t_ost"))
                    else "nije pokazan"
                )
                pairs[s, name] = (result, x, y, a[0]["result_sha256"])
                outputs.append(result)
    return pairs, outputs, used


def compare(pairs):
    out = []
    for factor, changes in CHANGES.items():
        for s, t in changes:
            for report in sorted(name for state, name in pairs if state == t):
                base, d, p, h0 = pairs[s, report]
                after, d1, p1, h1 = pairs[t, report]
                if factor != "obim":
                    check(h0 == h1, (s, t, report))
                row = {
                    "izvjestaj": report,
                    "faktor": factor,
                    "prije": s,
                    "poslije": t,
                    "obrazac_prije": base["obrazac"],
                    "obrazac_poslije": after["obrazac"],
                    "ponovljen": "da" if base["obrazac"] == after["obrazac"] == "da" else "nije pokazan",
                    "porast_D_ms": "",
                    "porast_P_ms": "",
                    "veci_porast_uz_detalje": "",
                }
                if factor == "WAN":
                    a, b, c, e = d["t_kor"], d1["t_kor"], p["t_kor"], p1["t_kor"]
                    row["porast_D_ms"] = round(median(b) - median(a), 4)
                    row["porast_P_ms"] = round(median(e) - median(c), 4)
                    if min(b) - max(a) > max(e) - min(c):
                        verdict = "da"
                    elif max(b) - min(a) < min(e) - max(c):
                        verdict = "obrnut poredak"
                    else:
                        verdict = "neodlučeno"
                    row["veci_porast_uz_detalje"] = verdict
                out.append(row)
    return out


def csv_text(rows):
    stream = io.StringIO(newline="")
    w = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return stream.getvalue()


QUESTIONS = {
    "Događaji": "Koliko događaja i koliki zbir vrijednosti pripadaju svakoj grupi?",
    "Spajanje": "Koliko je događaja aktivnih korisnika po grupi i koliki je zbir vrijednosti?",
    "Q13": "Koliki je zbir masa pošiljki pomnoženih s doplatom depoa po zoni?",
    "TPC-H Q04": "Koliko narudžbi po prioritetu ima barem jednu zakašnjelu stavku?",
    "TPC-H Q06": "Koliki je iznos popusta za odabrane stavke iz 1993. godine?",
    "TPC-H Q12": "Koliko je stavki višeg i nižeg prioriteta po načinu isporuke?",
}
for i in range(1, 10):
    QUESTIONS[f"Q{i:02}"] = (
        (ROOT / f"sql/q{i:02}.sql").read_text(encoding="utf8").splitlines()[0].removeprefix("-- ")
    )

PAIR_QUESTION = {
    "obim": "Smanjuje li regionalna agregacija broj dohvata i skraćuje li FDW čekanje pri oba obima?",
    "udio EU": "Smanjuje li regionalna agregacija broj dohvata i skraćuje li FDW čekanje pri obje raspodjele?",
    "WAN": "Smanjuje li regionalna agregacija broj dohvata i skraćuje li FDW čekanje pri oba WAN kašnjenja?",
}
SINGLE_QUESTION = {
    "obim": "Traži li isti upit više FDW dohvata pri većem obimu?",
    "udio EU": "Raste li udio EU u redovima iz baznih skenova?",
    "WAN": "Raste li vrijeme korijena plana uz dodatno WAN kašnjenje?",
    "više promjena": "Mijenja li se broj FDW dohvata uz više istovremenih promjena?",
}
LEVELS = [("T_gac", "GAC"), ("T_c", "koordinator"), ("T_w", "radni čvorovi")]
CLIENT = {"manje": "kraće", "više": "duže", "jednako": "jednako", "neodlučeno": "neodlučeno"}
LIMIT = "Veze planova i zadataka obnovljene su iz oznaka particija. Izvorni status traga je sačuvan."
PROTOCOLS = {
    k: json.loads((DATA / v / "protocol.json").read_text(encoding="utf8")) for k, v in DIRECTORIES.items()
}


def bnum(x, digits=0):
    return f"{x:,.{digits}f}".translate(str.maketrans(",.", ".,"))


def identify(q):
    if q.startswith("tpch_"):
        return "TPC-H " + q[-3:].upper()
    if q == "repartition_join":
        return "Spajanje"
    if q in ("gac_fanin", "regional_aggregate"):
        return "Događaji"
    return q.removeprefix("log_").split("_")[0].upper()


def setup(s, q):
    if s[0] == "W":
        name = "TPC-H SF=1, EU/US/APAC" if q.startswith("tpch_") else "125.000 pošiljki, EU 50%"
        return name + (", +60 ms" if s == "W60" else ", +0 ms")
    d = PROTOCOLS[s[0]]["states"][s]
    if s[0] == "S":
        name = f"{bnum(d['n_events'])} događaja, {bnum(d['n_users'])} korisnika, {d['n_buckets']} grupa"
    else:
        name = bnum(d["n"]) + " pošiljki"
    return f"{name}, EU {d['eu_share']:.0%}, +{d['delay_ms']} ms"


def sql_hash(panel, q):
    protocol = PROTOCOLS[panel]
    stmt = (ROOT / "sql" / (q + ".sql")).read_bytes()
    digest = hashlib.sha256(stmt).hexdigest()
    if panel == "W":
        check(digest == next(x["sql_sha256"] for x in protocol["queries"] if x["id"] == q), q)
    else:
        sql = protocol["queries"][q]["sql"] if panel == "L" else protocol["families"][q]
        check(sql.encode() == stmt, q)
    return digest


def validate(runs):
    with (ROOT / "tragovi.csv").open(encoding="utf8", newline="") as f:
        trace_list = list(csv.DictReader(f))
    traces = {(t["panel"], t["seq"]): t for t in trace_list}
    check(len(traces) == len(trace_list) == len({t["run_id"] for t in trace_list}) == 378, "tragovi")
    check(len({t["trace_json_sha256"] for t in trace_list}) == 378, "duplikati tragova")
    keys = set()
    for (s, q), group in runs.items():
        panel = s[0]
        digest = sql_hash(panel, q)
        n = 5 if panel == "S" else 3
        check(sorted(int(x["rep"]) for x in group) == list(range(1, n + 1)), (s, q))
        check(len({(r["result_sha256"], r["result_row_count"]) for r in group}) == 1, (s, q))
        for r in group:
            k = (panel, r["seq"])
            check(k not in keys, k)
            keys.add(k)
            t = traces[k]
            check(t["stanje"] == s and t["upit"] == q and t["ponavljanje"] == r["rep"], k)
            check(t["sql_sha256"] == digest and t["result_sha256"] == r["result_sha256"] != "", k)
            expected = ("ne", "actual_worker_plans") if q == "repartition_join" else ("da", "")
            check((t["potpun"], t["nepotpuni_slojevi"]) == expected, k)
            check(
                r["valid"] == r["time_valid"] == r.get("complete", "true") == "true"
                and int(r["queue_loss"]) == 0,
                k,
            )
            check(
                isclose(
                    float(r["t_kor"]), sum(float(r[m]) for m in ("t_reg", "t_lok", "t_ost")), abs_tol=1e-5
                ),
                k,
            )
            if panel != "W":
                check(int(r["W"]) == int(r["W_eu"]) + int(r["W_us"]) > 0, k)
                check(int(r["D_rep"]) == int(r["D_rep_eu"]) + int(r["D_rep_us"]), k)
                check(isclose(float(r["eu_W_share"]), int(r["W_eu"]) / int(r["W"])), k)
            if panel == "L":
                p = PROTOCOLS["L"]
                n_records = p["states"][s]["n"]
                check(int(r["result_row_count"]) == p["oracles_by_n"][str(n_records)][q]["row_count"], k)
            if panel == "W":
                expected_q = next(v for v in PROTOCOLS["W"]["queries"] if v["id"] == q)
                check(expected_q["expected_rows"] == int(r["result_row_count"]), k)
                if expected_q["expected_sha"]:
                    check(r["result_sha256"] == expected_q["expected_sha"], k)
            if "delay_ms" in r:
                check(int(r["delay_ms"]) == (60 if s in ("W60", "L5") else 0), k)
    check(keys == set(traces), "veza s tragovima")
    return traces


def answer_pairs(changes, pairs):
    outputs = []
    for row in changes:
        report, f, s, t = [row[k] for k in ("izvjestaj", "faktor", "prije", "poslije")]
        a, b = [pairs[x, report][0] for x in (s, t)]
        data = {
            "izvjestaj": report,
            "poslovno_pitanje": QUESTIONS[report],
            "faktor": f,
            "prije": s,
            "poslije": t,
            "pitanje": PAIR_QUESTION[f],
            "odgovor": row["ponovljen"],
            "uslovi_prije": setup(s, a["sql_D"]),
            "uslovi_poslije": setup(t, b["sql_D"]),
            "sql_D": a["sql_D"],
            "sql_P": a["sql_P"],
        }
        for label, d in [("prije", a), ("poslije", b)]:
            data["prenos_" + label] = (
                f"Dohvati {bnum(d['Kf_D'])} → {bnum(d['Kf_P'])}. "
                f"FDW čekanje {bnum(d['t_ost_D'], 1)} → {bnum(d['t_ost_P'], 1)} ms "
                f"(udio {bnum(d['u_ost_pct_D'], 2)}% → {bnum(d['u_ost_pct_P'], 2)}%)."
            )
            client = CLIENT[d["client_ms_ishod"]]
            data["klijent_" + label] = f"{bnum(d['client_ms_D'])} → {bnum(d['client_ms_P'])} ms ({client})"
        data["dodatno_pitanje"] = "Je li porast vremena korijena veći uz detalje?" if f == "WAN" else ""
        data["dodatni_odgovor"] = row["veci_porast_uz_detalje"]
        data["porast_D_ms"], data["porast_P_ms"] = row["porast_D_ms"], row["porast_P_ms"]
        data["objasnjenje"] = (
            "U oba stanja su svi izmjereni brojevi dohvata i trajanja FDW čekanja (ms) manji uz regionalnu agregaciju."
            if row["ponovljen"] == "da"
            else "Poredak nije utvrđen za obje mjere u oba stanja."
        )
        if f == "WAN":
            data["objasnjenje"] += (
                f" Porast medijana uz detalje iznosi {bnum(row['porast_D_ms'])} ms, a uz regionalnu agregaciju {bnum(row['porast_P_ms'])} ms."
            )
        for label, d in [("prije", a), ("poslije", b)]:
            for key in (
                "seq_D",
                "seq_P",
                "Kf_D",
                "Kf_P",
                "t_ost_D",
                "t_ost_P",
                "u_ost_pct_D",
                "u_ost_pct_P",
                "client_ms_D",
                "client_ms_P",
                "obrazac",
            ):
                data[key + "_" + label] = d[key]
        outputs.append(data)
    for report in sorted({q for s, q in pairs}):
        for f in CHANGES:
            if any(row["izvjestaj"] == report and row["faktor"] == f for row in outputs):
                continue
            check(f == "WAN" and report in {"Q02", "Q04", "Q05", "Q06"}, (report, f))
            row = dict.fromkeys(outputs[0], "")
            row.update(
                izvjestaj=report,
                poslovno_pitanje=QUESTIONS[report],
                faktor=f,
                pitanje=PAIR_QUESTION[f],
                odgovor="nije ispitano",
                dodatno_pitanje="Je li porast vremena korijena veći uz detalje?",
                dodatni_odgovor="nije ispitano",
                objasnjenje="U L5 nisu izvršene ove izvedbe. Nema para na višem WAN kašnjenju.",
            )
            outputs.append(row)
    return outputs


def ops(row):
    return set(row.get("ops_sig", row.get("op_set")).replace(" | ", ";").split(";"))


def spill(row):
    return ", ".join(label for key, label in LEVELS if int(row[key]) > 0) or "nema"


def span(arr):
    return bnum(min(arr), 1) + " – " + bnum(max(arr), 1)


def direction(result, any_change=False):
    if result == "neodlučeno":
        return "neodlučeno"
    return "da" if result == "više" or (any_change and result == "manje") else "ne"


def values(rows):
    check(all(ops(r) == ops(rows[0]) and spill(r) == spill(rows[0]) for r in rows), rows[0]["seq"])
    vals = {
        k: [float(r[k]) for r in rows]
        for k in ("Kf", "W", "Rg", "B", "D_rep", "t_kor", "t_ost", "client_ms", "T_gac", "T_c", "T_w")
    }
    vals["u_ost_pct"] = [100 * a / b for a, b in zip(vals["t_ost"], vals["t_kor"])]
    if "W_eu" in rows[0]:
        vals["EU_pct"] = [100 * int(r["W_eu"]) / int(r["W"]) for r in rows]
        if min(vals["D_rep"]) > 0:
            vals["EU_rep_pct"] = [100 * int(r["D_rep_eu"]) / int(r["D_rep"]) for r in rows]
    return vals


def transfer(r):
    # U panelu W podatak o broadcast prenosu čita se zasebno iz izvornih tragova.
    return (int(r["Kf"]) > 0, int(r["D_rep"]) > 0, r.get("D_bc_status"))


def structural_changes(a, b):
    """Porede se zabilježena obilježja u podacima, bez zaključivanja o nedostupnim slojevima."""

    check(all(transfer(r) == transfer(group[0]) for group in (a, b) for r in group), "kretanje podataka")
    changed = []
    if ops(a[0]) != ops(b[0]):
        changed.append("operatori po slojevima")
    if transfer(a[0]) != transfer(b[0]):
        changed.append("kretanje podataka")
    if spill(a[0]) != spill(b[0]):
        changed.append("slojevi sa disk spill blokovima")
    return " i ".join(changed) or "bez razlike u zapisu"


def placement(r):
    """Slojevi s agregacijom i spajanjem, bez razlikovanja algoritma spajanja."""
    operators = [op.split(":", 1) for op in ops(r)]
    aggregates = frozenset(layer for layer, op in operators if op == "Aggregate")
    joins = frozenset(layer for layer, op in operators if op in {"Hash Join", "Merge Join", "Nested Loop"})
    return aggregates, joins, transfer(r)


def check_similarity(runs, comparisons, pairs):
    """Naknadno poređenje prema mjestu obrade i vrstama prenosa, odvojeno od K1."""
    check(len(runs) == 114, "izvedbe po stanjima")
    profiles = {}
    for key, group in runs.items():
        check(len({(frozenset(ops(r)), transfer(r), spill(r)) for r in group}) == 1, key)
        profiles[key] = placement(group[0])
    print("Isti režim unutar epizode, broj epizoda", len(profiles))

    def same(s, t, q):
        return profiles[s, q] == profiles[t, q]

    primary = [(s, q) for s, q in runs if s.startswith("S") and s != "S0"]
    check(len(primary) == 15 and all(same("S0", s, q) for s, q in primary), "sličnost S")
    check(all(same(r["prije"], r["poslije"], r["upit"]) for r in comparisons), "jedan uslov")
    # Kontrola na istim stanjima, uz stvarno premještanje agregacije.
    for r in pairs:
        state = r["stanje"]
        a, b = (profiles[state, r[k]] for k in ("sql_D", "sql_P"))
        check("regional_operator" not in a[0] and "regional_operator" in b[0], r["izvjestaj"])
    print("Isto mjesto spajanja i agregacije i iste vrste prenosa, sintetička poređenja",
          len(primary), "po jednom uslovu", len(comparisons), "parovi s drugim mjestom agregacije", len(pairs))


def answer_sql(runs, changes):
    out = []
    for factor, transitions in changes.items():
        for s, t in transitions:
            for q in sorted(q for state, q in runs if state == t):
                name = identify(q)
                a, b = runs[s, q], runs[t, q]
                x, y = values(a), values(b)
                same = a[0]["result_sha256"] == b[0]["result_sha256"]
                if factor in ("udio EU", "WAN"):
                    check(same, (q, s, t, "rezultat"))
                field = {"obim": "Kf", "udio EU": "EU_pct", "WAN": "t_kor", "više promjena": "Kf"}[factor]
                result = order(x[field], y[field])
                answer = direction(result, factor == "više promjena")

                def change(k, digits=0, suffix="", x=x, y=y):
                    return f"{bnum(median(x[k]), digits)}{suffix} → {bnum(median(y[k]), digits)}{suffix}"

                if factor == "obim":
                    msg = f"Broj dohvata {change('Kf')} ({result}). Redovi predati GAC-u {change('Rg')}."
                elif factor == "udio EU":
                    msg = f"Udio EU u zabilježenim redovima baznih skenova {change('EU_pct', 2, '%')}. Broj dohvata {change('Kf')}."
                elif factor == "WAN":
                    msg = f"Medijan vremena korijena {change('t_kor', 1, ' ms')}. FDW čekanje {change('t_ost', 1, ' ms')}."
                    if result == "neodlučeno":
                        msg += " Rasponi vremena korijena se preklapaju."
                else:
                    msg = f"Dohvati {change('Kf')}. Redovi predati GAC-u {change('Rg')}. Pojedinačni učinak se ne može izdvojiti."
                    if t == "S4" and q != "gac_fanin":
                        v0, v1 = [median(float(r["B"]) / float(r["Rg"]) for r in group) for group in (a, b)]
                        msg += f" Bajtovi po redu {bnum(v0, 2)} → {bnum(v1, 2)} ({bnum(100 * (v1 / v0 - 1), 1)}%)."
                    if t == "S4" and q == "repartition_join":
                        check(
                            "regional_operator:Hash Join" in ops(a[0])
                            and "regional_operator:Merge Join" in ops(b[0]),
                            (s, t, q),
                        )
                        msg += " Hash Join prelazi u Merge Join."
                check(set(x) == set(y), (s, t, q))
                extra = {
                    "obim": ("W", "Raste li broj redova iz baznih skenova?"),
                    "udio EU": ("W", "Ostaje li isti ukupan broj redova iz baznih skenova?"),
                    "WAN": ("t_ost", "Raste li FDW čekanje?"),
                    "više promjena": ("Rg", "Raste li broj redova predatih GAC-u?"),
                }
                key, extra_question = extra[factor]
                extra_dir = order(x[key], y[key])
                extra_answer = direction(extra_dir)
                if factor == "udio EU":
                    extra_answer = (
                        "neodlučeno"
                        if extra_dir == "neodlučeno"
                        else ("da" if extra_dir == "jednako" else "ne")
                    )
                before, after = ops(a[0]), ops(b[0])
                detail = ""
                if "EU_rep_pct" in x and "EU_rep_pct" in y:
                    detail = (
                        f"Razmjena {change('D_rep')} B. Udio EU u razmjeni {change('EU_rep_pct', 2, '%')}."
                    )
                r = {
                    "panel": s[0],
                    "upit": q,
                    "izvjestaj": name,
                    "poslovno_pitanje": QUESTIONS[name],
                    "faktor": factor,
                    "prije": s,
                    "poslije": t,
                    "pitanje": SINGLE_QUESTION[factor],
                    "odgovor": answer,
                    "obrazlozenje": msg,
                    "dodatno_pitanje": extra_question,
                    "dodatni_odgovor": extra_answer,
                    "dodatna_mjera": key,
                    "dodatno_mjerenje": change(key, 1, " ms") if key == "t_ost" else change(key),
                    "promjena_strukture": structural_changes(a, b),
                    "uslovi_prije": setup(s, q),
                    "uslovi_poslije": setup(t, q),
                    "ogranicenje": LIMIT if q == "repartition_join" else "",
                    "isti_rezultat": "da" if same else "ne",
                    "smjer_mjere": result,
                    "FDW_rezidual_ms_ishod": order(x["t_ost"], y["t_ost"]),
                    "klijent_ishod": CLIENT[order(x["client_ms"], y["client_ms"])],
                    "spill_prije": spill(a[0]),
                    "spill_poslije": spill(b[0]),
                    "promjena_slojeva": "da" if spill(a[0]) != spill(b[0]) else "ne",
                    "novi_operatori": " | ".join(sorted(after - before)),
                    "izostali_operatori": " | ".join(sorted(before - after)),
                    "razmjena": detail,
                    "raspon_korijena_prije_ms": span(x["t_kor"]),
                    "raspon_korijena_poslije_ms": span(y["t_kor"]),
                    "seq_prije": " ".join(m["seq"] for m in a),
                    "seq_poslije": " ".join(m["seq"] for m in b),
                }
                for k in (
                    "Kf",
                    "W",
                    "EU_pct",
                    "Rg",
                    "B",
                    "D_rep",
                    "EU_rep_pct",
                    "t_kor",
                    "t_ost",
                    "u_ost_pct",
                    "client_ms",
                    "T_gac",
                    "T_c",
                    "T_w",
                ):
                    for label, v in [("prije", x), ("poslije", y)]:
                        r[k + "_" + label] = round(median(v[k]), 5) if k in v else ""
                out.append(r)
    return out


def enrich(states, pairs):
    for row in states:
        s, name = row["stanje"], row["izvjestaj"]
        _, d, p, _ = pairs[s, name]
        row["poslovno_pitanje"] = QUESTIONS[name]
        row["uslovi"] = setup(s, row["sql_D"])
        row["isti_rezultat"] = "da"  # provjereno u evaluate
        row["pitanje"] = "Je li klijent uz regionalnu agregaciju kraće čekao na rezultat?"
        row["odgovor"] = {"manje": "da", "više": "ne", "jednako": "ne", "neodlučeno": "neodlučeno"}[
            row["client_ms_ishod"]
        ]
        finding = {
            "manje": "Klijent kraće čeka uz regionalnu agregaciju.",
            "više": "Klijent duže čeka uz regionalnu agregaciju.",
            "neodlučeno": "Rasponi se preklapaju.",
            "jednako": "Klijent jednako dugo čeka.",
        }
        row["obrazlozenje"] = (
            f"Detalji {span(d['client_ms'])} ms. Regionalna agregacija {span(p['client_ms'])} ms. "
            + finding[row["client_ms_ishod"]]
        )
        for k in ("Kf", "t_ost", "u_ost_pct", "client_ms"):
            for typ, values_ in [("D", d), ("P", p)]:
                for func in (min, max):
                    row[f"{k}_{typ}_{func.__name__}"] = round(func(values_[k]), 5)


def check_partitions(runs):
    """Uskladiti naknadno povezane planove s profilima svih 30 izvršenja."""
    expected = {(r["seq"], region): r for (s, q), rows in runs.items()
                if s.startswith("S") and q == "repartition_join"
                for r in rows for region in ("eu", "us")}
    keys = set()
    with (ROOT / "particije.csv").open(encoding="utf8", newline="") as f:
        for row in csv.DictReader(f):
            region = row["region"]
            k = row["seq"], region
            check(k in expected, k)
            run = expected.pop(k)
            check(row["stanje"] == run["state"] and set(row["operatori"].split(" | ")) == ops(run), k)
            for field in ("W", "T_w"):
                check(float(row[field]) == int(run[field + "_" + region]), (k, field))
            check(int(row["radnici"]) + int(row["koordinator"]) == int(row["ocekivano"]) == 12, k)
            check(int(row["fragmenti"]) == 12 * int(row["shardovi"]) == 384, k)
            tasks = row["kljucevi"].split()
            check(len(tasks) == 12 and keys.isdisjoint(tasks), k)
            check(len({t.split(":")[0] for t in tasks}) == 1
                  and {int(t.split(":")[1]) for t in tasks} == set(range(12)), k)
            keys.update(tasks)
    check(not expected and len(keys) == 720, "raspored zadataka spajanja")


def synthetic_regimes(runs, traces):
    """Pet poređenja sa S0 po izvedbi. Razlika na poznatom sloju dovoljna je za promjenu."""
    outcomes = Counter()
    for (state, query), group in runs.items():
        if not state.startswith("S") or state == "S0":
            continue
        base = runs["S0", query]
        incomplete = {traces["S", r["seq"]]["nepotpuni_slojevi"] for r in base + group} - {""}
        if not incomplete:
            change = structural_changes(base, group)
            result = "očuvan" if change == "bez razlike u zapisu" else "promijenjen"
        else:
            # U ovim tragovima nedostaju samo veze s planovima radnih čvorova.
            check(incomplete == {"actual_worker_plans"}, (query, state, incomplete))
            def coordinator(rows):
                signatures = {frozenset(op for op in ops(r) if op.startswith("regional_operator:"))
                              for r in rows}
                check(len(signatures) == 1 and all(signatures), (query, state))
                return signatures.pop()
            result = "promijenjen" if coordinator(base) != coordinator(group) else "neodređen"
        outcomes[result] += 1
    check(outcomes == {"očuvan": 10, "promijenjen": 1, "neodređen": 4}, outcomes)
    print("Režim prema izvornim vezama sa zadacima", dict(outcomes))
    check_partitions(runs)
    changes = {(s, q): structural_changes(runs["S0", q], group)
               for (s, q), group in runs.items() if s.startswith("S") and s != "S0"}
    different = {k: v for k, v in changes.items() if v != "bez razlike u zapisu"}
    check(len(changes) == 15 and different == {("S4", "repartition_join"): "operatori po slojevima"},
          different)
    print("Nakon povezivanja po particijama očuvano", len(changes) - len(different), "od", len(changes))


def check_wan_traces(captures, traces):
    """Profili W nemaju D_bc_status. Provjeri prenos u grafu i planovima iz arhive."""
    checked = Counter()
    for (panel, seq), trace in traces.items():
        if panel != "W":
            continue
        path = captures / seq.zfill(2) / "trace-document.json.gz"
        raw = gzip.decompress(path.read_bytes())
        check(hashlib.sha256(raw).hexdigest() == trace["trace_json_sha256"], path)
        doc = json.loads(raw)
        check(doc["validation"]["valid"] and doc["validation"]["complete"], path)
        summary = doc["intermediate_result_graph"]["summary"]
        for field in ("broadcast_result_count", "broadcast_reader_count", "broadcast_worker_copy_count"):
            check(summary[field] == 0, (path, field))
        check(summary["broadcast_worker_copy_bytes_availability"] == "not_applicable", path)
        plans = [
            node["attributes"]["properties"]["Distributed Query"]
            for node in doc["operator_execution_graph"]["nodes"]
            if node["kind"] == "regional_operator" and "Distributed Query" in node["attributes"]["properties"]
        ]
        check(plans, (path, "nema regionalnog plana"))
        for plan in plans:
            for subplan in plan.get("Subplans", []):
                check(subplan["Result destination"] == "Write locally", (path, "odredište podplana"))
        checked[trace["stanje"], trace["upit"]] += 1
    check(len(checked) == 10 and set(checked.values()) == {3}, checked)
    print("WAN: u svih 30 sačuvanih tragova nema broadcast prenosa.")


def check_single_changes(rows):
    """Jedna SQL izvedba u dva stanja. Promjena operatora ima prednost pri brojanju."""
    counts = Counter()
    panels = Counter()
    new_layers = both = 0
    for row in rows:
        factor, panel = row["faktor"], row["panel"]
        panels[factor, panel] += 1
        operators = bool(row["novi_operatori"] or row["izostali_operatori"])
        before = {k for k, _ in LEVELS if row[k + "_prije"] > 0}
        after = {k for k, _ in LEVELS if row[k + "_poslije"] > 0}
        check((before != after) == (row["promjena_slojeva"] == "da"), row["upit"])
        check("kretanje podataka" not in row["promjena_strukture"], row["upit"])
        outcome = "operatori" if operators else "slojevi" if before != after else "isto"
        check((outcome == "isto") == (row["promjena_strukture"] == "bez razlike u zapisu"), row["upit"])
        counts[factor, outcome] += 1
        if outcome != "isto":
            check(panel == "L", (panel, row["upit"]))
        if after - before:
            new_layers += 1
            both += operators
        if factor == "WAN":
            check(row["FDW_rezidual_ms_ishod"] == "više", row["upit"])

    check((new_layers, both) == (19, 2), (new_layers, both))
    print("Jedan uslov: isti režim, promjena samo slojeva, promjena operatora")
    for factor, expected, sample in (
        ("WAN", (14, 0, 0), (3, 6, 5)),
        ("obim", (25, 9, 1), (3, 32, 0)),
        ("udio EU", (25, 8, 2), (3, 32, 0)),
    ):
        result = tuple(counts[factor, k] for k in ("isto", "slojevi", "operatori"))
        check(result == expected, (factor, result))
        check(tuple(panels[factor, p] for p in ("S", "L", "W")) == sample, panels)
        print(factor, *result)
    print("Novi sloj s upisima", new_layers, "od toga i promjena operatora", both)


def check_redistribution(runs):
    """Jednak obim uz 50% i 90% pošiljki u EU. Provjera po svakom ponavljanju."""
    for query in ("q04", "q05", "q06"):
        for version in ("detail", "partial"):
            key = f"{query}_{version}"
            before, after = runs["L2", key], runs["L4", key]
            check(len(before) == len(after) == 3, key)
            check(len({r["W"] for r in before + after}) == 1, key)
            check(all(int(r["T_w"]) == 0 for r in before), key)
            check(all(int(r["T_w"]) == int(r["T_w_eu"]) > 0 and int(r["T_w_us"]) == 0
                      for r in after), key)
    for state in ("L2", "L4"):
        group = runs[state, "q09_detail"]
        check(len(group) == 3, state)
        check(all((int(r["T_w"]) > 0, int(r["T_c"]) > 0) == (state == "L2", state == "L4")
                  for r in group), (state, "q09_detail"))


def tables(wan_traces=None):
    runs = load_runs()
    traces = validate(runs)
    if wan_traces is not None:
        check_wan_traces(wan_traces, traces)
    synthetic_regimes(runs, traces)
    pairs, states, used = evaluate(runs)
    changes = compare(pairs)
    enrich(states, pairs)
    answers = answer_pairs(changes, pairs)
    one = answer_sql(runs, CHANGES)
    multi = answer_sql(runs, {"više promjena": [("S0", "S4"), ("S0", "S5")]})
    check(len(pairs) == 40 and len(changes) == 30 and len(answers) == 34, "parovi")
    check(len(one) == 84 and len(multi) == 6, "po upitu")
    check_single_changes(one)
    check_redistribution(runs)
    check_similarity(runs, one, states)
    check({(r[k], r["upit"]) for r in one + multi for k in ("prije", "poslije")} == set(runs), "obuhvat")
    check(len({(r["prije"], r["poslije"], r["upit"]) for r in one + multi}) == 90, "duplikati")
    # Svaka logistička izvedba poredi se s vlastitim polaznim stanjem.
    logistic = {q for s, q in runs if s == "L0"}
    changed = {
        q for (s, q), group in runs.items()
        if s.startswith("L") and structural_changes(runs["L0", q], group) != "bez razlike u zapisu"
    }
    check(len(logistic) == 16 and len(logistic - changed) == 7, "opstanak režima")
    spill_changes = {(r["prije"], r["poslije"], r["upit"]) for r in one if r["promjena_slojeva"] == "da"}
    changed_pairs = sum(
        any((r["prije"], r["poslije"], r[k]) in spill_changes for k in ("sql_D", "sql_P"))
        for r in answers if r["prije"]
    )
    check(changed_pairs == 8, "parovi s promjenom slojeva")
    print("Očuvan režim u logistici", len(logistic - changed), "od", len(logistic))
    print("Parovi s promjenom slojeva", changed_pairs, "od", len(changes))
    check(
        not any(t["potpun"] != "da" for t in traces.values() if (t["stanje"], t["upit"]) in used),
        "parovi nepotpuni",
    )
    print("Mjerenja po panelu", dict(Counter(t["panel"] for t in traces.values())))
    print("Izvorna potpunost tragova", dict(Counter(t["potpun"] for t in traces.values())))
    print("Mjerenja u parovima", sum(len(runs[k]) for k in used), "od", len(traces))
    for f in CHANGES:
        print(
            f,
            "parovi",
            dict(Counter(r["odgovor"] for r in answers if r["faktor"] == f)),
            "isti SQL",
            dict(Counter(r["odgovor"] for r in one if r["faktor"] == f)),
        )
    print(
        "Veći porast vremena uz detalje",
        dict(Counter(r["veci_porast_uz_detalje"] for r in changes if r["faktor"] == "WAN")),
    )
    print("Kraće trajanje na klijentu uz regionalnu agregaciju", dict(Counter(r["odgovor"] for r in states)))
    return {"odgovori.csv": answers, "stanja.csv": states, "po-upitu.csv": one, "kombinacije.csv": multi}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--izvoz", type=Path, help="Zapisati izvedene CSV tabele u novi direktorij")
    parser.add_argument("--wan-tragovi", type=Path, help="Direktorij captures panela W iz arhive tragova")
    args = parser.parse_args()
    dest = args.izvoz
    dataset = tables(args.wan_tragovi)
    if dest:
        dest.mkdir(parents=True, exist_ok=False)
    for file, rows in dataset.items():
        data = csv_text(rows)
        if dest:
            (dest / file).write_text(data, encoding="utf8", newline="")
        else:
            check(data.encode() == (ROOT / file).read_bytes(), file)
    print("Provjera završena." if dest is None else "Izvoz završen.")


if __name__ == "__main__":
    main()
