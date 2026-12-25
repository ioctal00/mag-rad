"""Razmjena pri promjeni širine ključa i obima. Provjera ili obnova 48 snimaka."""
import argparse
import csv
import hashlib
import json
import sys
import tarfile
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = ROOT / "dokazi/12-makro-profil-i-prenos/h1-kampanja-500"


def by_id(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
        assert len(rows) == len({r["id"] for r in rows})
        return {r["id"]: r for r in rows}


def restore(folder, keys):
    """Opciona obnova iz izvornog paketa, bez pristupa klasteru."""
    sys.path.insert(0, str(ROOT / "citracer/src"))
    from citracer.analysis.trace_ir import BASE_SCANS
    from citracer.core.plan_rows import plan_row_measurement
    from citracer.trace.document import build_trace_document

    with (SOURCE / "izvrsenja.csv").open(encoding="utf-8", newline="") as f:
        index = {r["id"]: r for r in csv.DictReader(f) if r["vrsta"] == "mjerenje"}
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["id", "W", "D_rep_B", "rezultat"])
    for key in sorted(keys):
        entry = index[key]
        path = (folder / entry["arhiva"]).resolve()
        assert path.is_relative_to(folder)
        with path.open("rb") as file:
            assert hashlib.file_digest(file, "sha256").hexdigest() == entry["arhiva_sha256"]
        with tarfile.open(path, "r:gz") as tar:
            bundle = json.load(tar.extractfile("./source/collector-bundle.json"))
        doc = build_trace_document(bundle)
        assert doc["validation"]["complete"] and doc["validation"]["valid"]
        assert doc["trace_token"] == entry["run_id"]
        graph = doc["operator_execution_graph"]
        assert sum(e["relation"] == "actual_worker_plan" for e in graph["edges"]) == 24
        sql, = [n["attributes"]["source_remote_sql"] for n in graph["nodes"]
                if n["kind"] == "regional_execution"]
        assert key in sql
        w = 0
        for node in graph["nodes"]:
            if node["kind"] != "worker_operator":
                continue
            props = node["attributes"]["properties"]
            if props["Node Type"] in BASE_SCANS:
                m = plan_row_measurement(props)
                assert m["availability"] == "complete"
                rows = m["effective_rows_total"]
                assert rows == int(rows) and rows >= 0
                w += int(rows)
        files = doc["intermediate_result_graph"]
        batches = [n["attributes"]["transfer_bytes"] for n in files["nodes"]
                   if n["kind"] == "transfer_batch"]
        assert len(batches) == 192
        assert all(b["availability"] == "observed" and b["unit"] == "bytes" for b in batches)
        size = sum(b["value"] for b in batches)
        assert size == files["summary"]["repartition_transfer_bytes"] == int(size)
        writer.writerow([key, w, int(size), doc["execution_state"]["result_evidence"]["result_sha256"]])


def check():
    data = by_id(HERE / "sirina-kljuca.csv")
    original = by_id(SOURCE / "preraspodjela.csv")
    assert data.keys() == original.keys() and len(data) == 48
    cells = {}
    for key, row in data.items():
        panel, family, scale, label, width = key.split("_")
        assert panel == "m16" and label == "kljuc"
        assert original[key]["pokrivenost_bajtova"] == "complete"
        size = int(row["D_rep_B"])
        assert size == float(original[key]["D_rep_B"])
        assert int(row["W"]) > 0 and len(row["rezultat"]) == 64
        cells[family, int(scale[1:]), int(width)] = (size, int(row["W"]), row["rezultat"])
    families = {k[0] for k in cells}
    assert len(families) == 4
    widths, scales = (8, 32, 96, 192), (1, 4, 16)
    for family in families:
        for s in scales:
            # Pri istom obimu širi se samo ključ, broj redova i odgovor ostaju isti.
            assert len({cells[family, s, w][1:] for w in widths}) == 1
    by_width, by_scale = [], []
    for (f, s, w), (g, t, v) in combinations(sorted(cells), 2):
        if f != g or s == t:
            continue
        a, x, _ = cells[f, s, w]
        b, y, _ = cells[g, t, v]
        # Kod iste širine provjerava se obim. Inače se prati širina
        # uprkos promjeni obima. Uporedi razlomke bez zaokruživanja.
        target = t - s if w == v else v - w
        scores = (target * (b - a) > 0, target * (b * x - a * y) > 0)
        (by_scale if w == v else by_width).append(scores)
    assert len(by_width) == 144 and len(by_scale) == 48
    assert [sum(col) for col in zip(*by_width)] == [94, 144]
    assert [sum(col) for col in zip(*by_scale)] == [48, 36]
    return cells


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arhiva", type=Path, help="Korijen s poddirektorijem runs. Obnovljeni CSV ide na standardni izlaz.")
    args = parser.parse_args()
    if args.arhiva:
        restore(args.arhiva.resolve(), by_id(SOURCE / "preraspodjela.csv"))
    else:
        cells = check()
        for s, w in ((16, 8), (1, 192)):
            b, n, _ = cells["dnevnik", s, w]
            print(f"Dnevnik {s}x, ključ {w} B, {b} B na {n} redova, {b/n:.2f} B po redu")
        print("Ispravan redoslijed širina uz promjenu obima. Ukupno 94/144, po redu 144/144.")
        print("Ispravan redoslijed obima uz istu širinu. Ukupno 48/48, po redu 36/48.")
