"""Obnovi koordinatorove brojače iz 378 izvornih tragova. CSV ide na standardni izlaz."""

import argparse
import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.coordinator_accounting import build_coordinator_ledger

SOURCES = {"vanjski": "outer_plans", "zadaci": "local_tasks", "priprema": "internal_stages"}


def blocks(trace, archive):
    seq = trace["seq"].zfill(2 if trace["panel"] == "W" else 3)
    path = archive / seq / "trace-document.json.gz"
    raw = gzip.decompress(path.read_bytes())
    if hashlib.sha256(raw).hexdigest() != trace["trace_json_sha256"]:
        raise ValueError(f"Kontrolna suma traga se ne podudara ({path})")
    doc = json.loads(raw)
    regions = build_coordinator_ledger(doc, build_typed_boundary_ledger(doc))["by_region"]
    for region in sorted(regions):
        row = {"panel": trace["panel"], "seq": trace["seq"], "region": region}
        roots = regions[region]["coordinator_plan_root_resources"]
        total = roots["temp_written_blocks"]
        if total["coverage_status"] != "complete":
            raise ValueError(f"Nepotpun obračun koordinatora ({path}, {region})")
        for name, source in SOURCES.items():
            part = roots["components"][source]
            value = part["temp_written_blocks"]["value"] if part["statement_count"] else 0
            if value is None or value < 0 or int(value) != value:
                raise ValueError(f"Neispravno očitanje ({path}, {region}, {source})")
            row[name] = int(value)
        if sum(row[name] for name in SOURCES) != total["value"]:
            raise ValueError(f"Korijeni se ne mogu sabrati ({path}, {region})")
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for panel in "SLW":
        parser.add_argument(panel, type=Path, help=f"Direktorij captures za panel {panel}")
    archives = vars(parser.parse_args())
    with Path(__file__).with_name("tragovi.csv").open(encoding="utf8", newline="") as stream:
        rows = [r for t in csv.DictReader(stream) for r in blocks(t, archives[t["panel"]])]
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
