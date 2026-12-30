"""Read the local catalogue, optionally export one canonical trace as JSON."""
import argparse
import csv
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "local/katalog-izvrsenja/katalog.sqlite"


def write_csv(cursor):
    writer = csv.writer(sys.stdout)
    writer.writerow([c[0] for c in cursor.description])
    writer.writerows(cursor)


def archive_path(root, digest):
    """Nađi snimak po sadržaju, nezavisno od izvorne putanje i načina pakovanja."""
    for sums in (root / "SHA256SUMS", root / "08-inventar/SHA256SUMS"):
        if not sums.is_file():
            continue
        with sums.open(encoding="utf-8") as items:
            for line in items:
                if not line.startswith(digest + "  "):
                    continue
                path = (sums.parent / line.rstrip("\r\n").split("  ", 1)[1]).resolve()
                if not path.is_relative_to(root) or not path.is_file():
                    continue
                with path.open("rb") as data:
                    if hashlib.file_digest(data, "sha256").hexdigest() != digest:
                        raise SystemExit(f"Kontrolna suma se ne podudara za {path}")
                return path
    raise SystemExit("Snimak iz historijskog kataloga nije pronađen u ovoj arhivi.")


def export_trace(row, destination, archive_root=None):
    path = (archive_path(archive_root, row["evidence_sha256"]) if archive_root
            else ROOT / row["evidence_path"])
    kind = row["evidence_kind"]
    if kind == "tar:raw":
        raise SystemExit(f"Ovaj slučaj ima sirovu arhivu: {path}")
    # Publish only after a complete read. Preserve any existing output.
    with tempfile.NamedTemporaryFile(dir=destination.parent) as temp:
        if kind == "tar:trace":
            with tarfile.open(path, "r:gz") as archive:
                with archive.extractfile(row["evidence_member"]) as source:
                    shutil.copyfileobj(source, temp)
        else:
            with (gzip.open(path, "rb") if kind == "trace.json.gz" else path.open("rb")) as source:
                shutil.copyfileobj(source, temp)
        temp.flush()
        os.link(temp.name, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arhiva", type=Path, help="Korijen raspakovane arhive s cjelinom 00.")
    parser.add_argument("--id", help="Tačan run_id. Prikaži SQL, konfiguraciju i izvore.")
    parser.add_argument("--izvezi-trag", type=Path, help="Uz --id, raspakuj kanonski trag u novu JSON datoteku.")
    parser.add_argument("--korpus")
    parser.add_argument("--kolekcija")
    parser.add_argument("--profil")
    parser.add_argument("--faza")
    parser.add_argument("--familija")
    parser.add_argument("--topologija", help="Npr. apac=6,eu=6,us=6")
    parser.add_argument("--operator", help="Naziv izvršenog operatora, npr. Hash Join")
    parser.add_argument("--tabela", help="Dio imena relacije iz izvršenog plana, uključujući naziv sharda.")
    parser.add_argument("--kvalitet", choices=("complete", "partial", "raw-only"))
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if args.izvezi_trag and not args.id:
        parser.error("--izvezi-trag zahtijeva --id")
    if args.limit < 1:
        parser.error("--limit mora biti pozitivan")
    root = args.arhiva.resolve() if args.arhiva else None
    index = root / "00-dataset-i-katalog/katalog-izvrsenja/katalog.sqlite" if root else INDEX
    if not index.is_file():
        parser.error(f"Nedostaje katalog {index}. Provjerite putanju --arhiva.")
    with sqlite3.connect(index.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if args.id:
            row = db.execute("SELECT * FROM runs WHERE run_id=?", (args.id,)).fetchone()
            if not row:
                raise SystemExit(f"Nepoznat run_id: {args.id}")
            if args.izvezi_trag:
                export_trace(row, args.izvezi_trag, root)
            else:
                record = dict(row)
                profile = db.execute("SELECT * FROM profiles WHERE corpus=? AND profile=?",
                                     (record["corpus"], record["profile"])).fetchone()
                if profile:
                    record["profile_evidence"] = dict(profile)
                for table in ("planned_conditions", "campaign_design", "fdw_branches", "assets"):
                    record[table] = [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE run_id=?", (args.id,))]
                print(json.dumps(record, ensure_ascii=False, indent=2))
            return
        filters = {"s.collection": args.kolekcija, "s.corpus": args.korpus, "s.profile": args.profil, "s.phase": args.faza,
                   "s.family": args.familija, "s.topology": args.topologija, "s.quality": args.kvalitet}
        conditions = [f"{field}=?" for field, val in filters.items() if val is not None]
        values = [val for val in filters.values() if val is not None]
        pred = []
        if args.operator is not None:
            pred.append("o.operator=?")
            values.append(args.operator)
        if args.tabela is not None:
            pred.append("instr(lower(o.relation_name),lower(?))>0")
            values.append(args.tabela)
        if pred:
            conditions.append("EXISTS (SELECT 1 FROM operators o WHERE o.run_id=s.run_id AND " + " AND ".join(pred) + ")")
        if not conditions:
            write_csv(db.execute("SELECT * FROM corpora ORDER BY runs DESC,corpus"))
            return
        where = " AND ".join(conditions)
        write_csv(db.execute(f"""SELECT s.corpus,s.case_id,s.phase,s.profile,s.family,s.quality,s.run_id
                                 FROM selection s WHERE {where} ORDER BY s.case_id,s.run_id LIMIT ?""",
                             [*values, args.limit]))


if __name__ == "__main__":
    main()
