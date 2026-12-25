"""Serijski izmjeri iste ulaze, uz zaseban Python proces za svaku rekonstrukciju."""
import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="novi izlazni CSV")
    parser.add_argument("--archive", type=Path, default=Path.home() / "eldin")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    source = here.parents[2] / "citracer/src"
    env = dict(os.environ, PYTHONPATH=str(source), PYTHONHASHSEED="0")
    with (here / "uzorci.csv").open() as handle:
        inputs = list(csv.DictReader(handle))
    # Provjere ulaza završiti prije mjerenja, istim redoslijedom za oba builda.
    for row in inputs:
        with (args.archive / row["archive_path"]).open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != row["sha256"]:
                raise ValueError(f"Pogrešan ulaz: {row['archive_path']}")
    fields = ["sha256", "elapsed_ms", "peak_rss_kib", "account_sha256",
              "trace_schema", "account_schema", "python"]
    with args.output.open("x", newline="") as handle:
        writer = csv.DictWriter(handle, fields, lineterminator="\n")
        writer.writeheader()
        for row in inputs:
            path = args.archive / row["archive_path"]
            result = subprocess.check_output(
                [sys.executable, "-B", str(here / "izmjeri.py"), str(path)], env=env, text=True
            )
            writer.writerow({"sha256": row["sha256"], **json.loads(result)})
            handle.flush()


if __name__ == "__main__":
    main()
