"""Provjeri lokalne kopije, a po izboru i izvorne artefakte u arhivi ~/eldin."""
import argparse
import csv
import hashlib
from pathlib import Path


def read_rows(path):
    with path.open() as handle:
        return list(csv.DictReader(handle))


def verify(path, expected):
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 se razlikuje: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    entries = read_rows(here / "izvori.csv")
    local = [r for r in entries if r["repo_path"]]
    for r in local:
        verify(here.parents[1] / r["repo_path"], r["sha256"])
    offline = here / "offline"
    for line in (offline / "SHA256SUMS").read_text().splitlines():
        expected, name = line.split()
        verify(offline / name, expected)
    samples = read_rows(offline / "uzorci.csv")
    current = read_rows(here / "offline/monorepo-prije.csv")
    sample_ids = [r["sha256"] for r in samples]
    if len(set(sample_ids)) != 50 or sample_ids != [r["sha256"] for r in current]:
        raise ValueError("Offline panel je nepotpun ili je promijenjen redoslijed ulaza.")
    print(f"{len(local)} lokalnih otisaka odgovara arhivskom manifestu. Oba offline panela imaju iste ulaze.")
    if args.archive:
        for r in entries:
            verify(args.archive / r["archive_path"], r["sha256"])
        for r in samples:
            verify(args.archive / r["archive_path"], r["sha256"])
        print(f"Provjereno {len(entries)} izvornih datoteka i {len(samples)} arhivskih ulaza.")


if __name__ == "__main__":
    main()
