"""Uporedi dva prolaza istog offline panela nakon provjere ulaza i izlaza."""
import argparse
import csv
from pathlib import Path
from statistics import median


def read(path):
    with path.open() as handle:
        return list(csv.DictReader(handle))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prije", type=Path)
    parser.add_argument("poslije", type=Path)
    args = parser.parse_args()
    before, after = read(args.prije), read(args.poslije)
    panel = read(Path(__file__).with_name("uzorci.csv"))
    if not len(before) == len(after) == len(panel):
        raise SystemExit("Različit broj mjerenja ili nedovršen panel.")
    for a, b, src in zip(before, after, panel):
        if a["sha256"] != src["sha256"] or b["sha256"] != src["sha256"]:
            raise SystemExit(f"Promijenjen ulaz ili redoslijed kod {src['sha256']}.")
        for key in ("account_sha256", "trace_schema", "account_schema", "python"):
            if a[key] != b[key]:
                raise SystemExit(f"Razlika za {key} na ulazu {src['sha256']}.")
    for field, unit in [("elapsed_ms", "ms"), ("peak_rss_kib", "KiB")]:
        old = [float(r[field]) for r in before]
        new = [float(r[field]) for r in after]
        savings = [a - b for a, b in zip(old, new)]
        print(f"{unit}: medijan prije {median(old):.2f}, poslije {median(new):.2f}, "
              f"medijan uparenih ušteda {median(savings):.2f}, "
              f"manje u {sum(x > 0 for x in savings)}/{len(savings)} slučajeva.")


if __name__ == "__main__":
    main()
