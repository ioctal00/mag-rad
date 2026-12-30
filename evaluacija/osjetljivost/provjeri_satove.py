#!/usr/bin/env python3
"""Obnovi procjene nesigurnosti satova u 500 izvršenja na osnovnom klasteru."""
import argparse
import csv
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path
from statistics import median
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv"
sys.path.insert(0, str(ROOT / "citracer/src"))
from citracer.core.clock import align_timestamp


def capture(root, row):
    path = (root / row["arhiva"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Putanja izvan arhive za {row['id']}")
    return read_capture(path.read_bytes(), row)


def read_capture(raw, row):
    """Isti izvorni snimak iz raspakovane kampanje ili iz ZIP-a s tragovima."""
    if hashlib.sha256(raw).hexdigest() != row["arhiva_sha256"]:
        raise ValueError(f"Različit SHA-256 za {row['arhiva']}")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r|gz") as archive:
        for entry in archive:
            if entry.isfile() and entry.name.removeprefix("./") == "source/collector-bundle.json":
                data = json.load(archive.extractfile(entry))
                if data["query_run_id"] != row["run_id"]:
                    raise ValueError(f"Pogrešno izvršenje u {row['arhiva']}")
                return data
    raise ValueError(f"Nema izvornog snimka u {row['arhiva']}")


class Segment(NamedTuple):
    start: float
    end: float
    branch: str
    clock_id: tuple
    uncertainty_ms: float
    local: dict


def separation(left, right):
    """Razmak i procjena nesigurnosti kraja prve i početka druge grane, u ms."""
    u = (left.local["end_boundary_uncertainty_ms"]
         + right.local["start_boundary_uncertainty_ms"])
    if left.clock_id == right.clock_id:
        # Isti sat. Nije potrebno dva puta uključiti isti pomak prema kontroleru.
        ns = right.local["start_monotonic_ns"] - left.local["end_monotonic_ns"]
        return ns / 1_000_000, u
    return (right.start - left.end) * 1000, u + left.uncertainty_ms + right.uncertainty_ms


def walk(node, path=()):
    yield path, node
    for i, child in enumerate(node.get("Plans", [])):
        yield from walk(child, path + (i,))


def branch_statements(data):
    """Svaka regionalna naredba u O1 pripada jednoj grani. Grana može imati više naredbi."""
    run = data["query_run_id"]
    nodes = [n for _, n in walk(data["gac_plan"]["Plan"]) if n["Node Type"] == "Foreign Scan"]
    scans = {n["Citracer Branch ID"]: n for n in nodes}
    if not scans or not all(scans) or len(scans) != len(nodes):
        raise ValueError(f"Nepoznate ili ponovljene oznake FDW grana u {run}")
    lookup = {}
    for branch in data["gac_network_observation"]["fdw_branches"]:
        key = branch["remote_address"], branch["cursor_number"]
        op = scans.pop(branch["branch_id"], None)
        if op is None:
            raise ValueError(f"Nepoznata ili ponovljena FDW grana u {run}")
        if key in lookup or op["Citracer Cursor Number"] != branch["cursor_number"]:
            raise ValueError(f"Dvosmislen kursor u {run}")
        lookup[key] = op
    if scans:
        raise ValueError(f"Nedostaju mrežna očitanja za {run}")
    unseen = set(lookup)
    for plan in data["regional_plans"]:
        key = plan["coordinator_endpoint"], plan["fdw_cursor_number"]
        op = lookup.get(key)
        if op is None or op["Remote SQL"] != plan["source_remote_sql"]:
            raise ValueError(f"Nepodudaran kursor ili udaljeni SQL u {run}")
        unseen.discard(key)
        yield op["Citracer Branch ID"], plan
    if unseen:
        raise ValueError(f"Nedostaje regionalni plan za FDW granu u {run}")


def summary(data):
    clocks = {}
    spans = []
    for branch, plan in branch_statements(data):
        node = plan["region"] + "-coord-1"
        clock = data["clock_alignment"][node]
        # Izvorna očitanja prije i poslije upita već isključuju obradu na serveru.
        u = max(clock[k]["network_round_trip_ms"] for k in ("start_probe", "finish_probe")) / 2
        if u != plan["clock_alignment"]["uncertainty_ms"]:
            raise ValueError(f"Nepodudarna procjena pomaka za {node}")
        clocks[node] = u
        timing = plan["executor_timing"]
        if not timing["complete"] or timing["dropped_segment_count"]:
            raise ValueError(f"Nepotpuno vrijeme za {node}")
        domain = (node, timing["clock_boot_id"], timing["clock_namespace"])
        if timing["clock"] != "clock_monotonic" or not all(domain):
            raise ValueError(f"Nepoznat sat za {node}")
        for seg in timing["segments"]:
            if seg["kind"] != "run":
                continue
            a = align_timestamp(seg["started_at_unix"], clock)
            b = align_timestamp(seg["finished_at_unix"], clock)
            if not a or not b or a["status"] != "available" or b["status"] != "available":
                raise ValueError(f"Segment izvan perioda mjerenja za {node}")
            spans.append(Segment(a["normalized_at_unix"], b["normalized_at_unix"],
                                 branch, domain, u, seg))

    spans.sort(key=lambda s: s.start)
    same = different = 0
    margins = []
    for left, right in zip(spans, spans[1:]):
        gap, uncertainty = separation(left, right)
        if gap < 0:
            raise ValueError(f"Preklapanje segmenata u {data['query_run_id']}")
        if left.branch == right.branch:
            continue
        if left.clock_id == right.clock_id:
            same += 1
        else:
            different += 1
        margins.append(gap - uncertainty)
    return dict(koordinatori=len(clocks), maks_ms=max(clocks.values()), segmenti=len(spans),
                isti_sat=same, razliciti_satovi=different,
                min_razmak_umanjen_za_nesigurnost_ms=min(margins, default=""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arhiva", type=Path, help="Direktorij koji sadrži runs/ iz kampanje O1")
    parser.add_argument("izlaz", type=Path, help="Novi CSV")
    args = parser.parse_args()
    root = args.arhiva.resolve()
    with INDEX.open(encoding="utf-8", newline="") as table:
        rows = [dict(red=r["red"], id=r["id"], **summary(capture(root, r)))
                for r in csv.DictReader(table) if r["vrsta"] == "mjerenje"]
    with args.izlaz.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} izvršenja. Medijan najveće nesigurnosti po izvršenju "
          f"iznosi {median(r['maks_ms'] for r in rows):.3f} ms.")


if __name__ == "__main__":
    main()
