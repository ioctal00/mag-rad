"""Kopiraj tačno navedene bundle-e na disk i provjeri hash svakog člana arhive."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from pokreni import config, ssh


def members(records):
    runs = {}
    for row in records:
        if row["arm"] != "full":
            continue
        ident = row["run_id"]
        if not re.fullmatch(r"\d{8}T\d{6}\.\d{6}Z--[a-zA-Z0-9_-]+",ident) or ident in runs:
            raise ValueError(ident)
        runs[ident] = row["bundle_sha256"]
    return {f"{run}/source/collector-bundle.json":checksum for run,checksum in runs.items()}


def check(path, files):
    seen = set()
    with tarfile.open(path,"r:gz") as archive:
        for member in archive:
            if member.name not in files or member.name in seen or not member.isfile():
                raise ValueError(member.name)
            with archive.extractfile(member) as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=files[member.name]:
                    raise ValueError(member.name)
            seen.add(member.name)
    if seen!=files.keys():
        raise ValueError("U arhivi nedostaju snimci")
    print(f"Potvrđen SHA-256 za {len(seen)} collector bundle-a.")


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("izvrsenja",type=Path)
    cli.add_argument("arhiva",type=Path)
    cli.add_argument("--provjeri",action="store_true")
    args=cli.parse_args()
    files=members([json.loads(line) for line in args.izvrsenja.read_text().splitlines()])
    if args.provjeri:
        check(args.arhiva,files)
        return
    key,_,hosts=config()
    cmd=[*ssh(key,hosts["eu-analytics-1"]["ansible_host"]),
         "tar -C /var/lib/citracer-controller/runs -czf - --verbatim-files-from --files-from=-"]
    with tempfile.NamedTemporaryFile(dir=args.arhiva.parent) as temp:
        subprocess.run(cmd,input=("\n".join(files)+"\n").encode(),stdout=temp,check=True,timeout=360)
        temp.flush()
        check(temp.name,files)
        os.link(temp.name,args.arhiva)


if __name__=="__main__":
    main()
