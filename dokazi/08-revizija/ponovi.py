"""Ponovo izvedi objavljene analize u privremenom direktoriju i uporedi rezultate."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BENCH = ROOT / "benchmarks/rezijski-trosak-upareni"
PHASE = ROOT / "benchmarks/reprezentacije-v1/faza1_prosirivanje"


def compare(expected, actual, location=""):
    if isinstance(expected, dict) and isinstance(actual, dict) and expected.keys()==actual.keys():
        for key in expected:
            compare(expected[key],actual[key],location+"."+str(key))
        return
    if isinstance(expected,list) and isinstance(actual,list) and len(expected)==len(actual):
        for i,(a,b) in enumerate(zip(expected,actual)):
            compare(a,b,f"{location}[{i}]")
        return
    if expected==actual:
        return
    try:
        if math.isclose(float(expected),float(actual),rel_tol=1e-9,abs_tol=1e-10):
            return
    except (ValueError,TypeError):
        pass
    raise ValueError(f"Odstupanje u {location}: {str(expected)[:100]} / {str(actual)[:100]}")


def load(path):
    if path.suffix==".json":
        return json.loads(path.read_text())
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def run(script,*args):
    env=dict(os.environ,OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1")
    subprocess.run([sys.executable,str(script),*(str(a) for a in args)],check=True,cwd=ROOT,env=env)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arhiva",type=Path,help="dodatno provjeri originalne protokole i tragove u arhivi eldin")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="citracer-revizija-") as name:
        tmp=Path(name)
        for script in ("h1.py","h2.py","h3.py","h3_balansiranje.py","tehnicka.py"):
            run(HERE/script,"--out",tmp)
        for script, result in [("run_phase1_analyses.py","h1-ablacije-11D.json"),
                               ("run_phase1_prefreeze_audits.py","h1-provjere-11D.json")]:
            run(PHASE/script,"--out",tmp/result)
        run(BENCH/"obracunaj.py",HERE/"ulazi/online","--out",tmp)
        expected_files={p.name for p in (HERE/"rezultati").iterdir() if p.is_file()}
        if expected_files!={p.name for p in tmp.iterdir()}:
            raise ValueError("Rezultati ne pokrivaju sve objavljene tabele")
        for f in sorted(expected_files):
            compare(load(HERE/"rezultati"/f),load(tmp/f),f)
        for src,copy in [("h1-razvojni-poredak-parova.csv","h1_razvojni_poredak_parova.csv"),
                         ("h1-zakljucani-test.csv","h1_zakljucani_test.csv")]:
            if (tmp/src).read_bytes()!=(ROOT/"evaluacija/podaci"/copy).read_bytes():
                raise ValueError(f"Notebook koristi drugo izdanje datoteke {copy}")
        if args.arhiva:
            archive=args.arhiva.expanduser().resolve()
            campaign=archive/"master-regimes-infra/generated/runs/citracer-campaign/20260825-accounting-large-corpus-v1"
            ext=tmp/"arhiva"
            ext.mkdir()
            run(HERE/"izdvoji_ulaze.py",campaign,"--ulazi",ext,"--okruzenje",ext/"corpus_environment.csv")
            run(HERE/"izdvoji_h4.py","--archive",archive,"--out",ext/"h4-batchevi.csv")
            for f in ("diff-126.csv","izvorne-datoteke.json","h4-batchevi.csv","corpus_environment.csv"):
                ref = ROOT/"benchmarks/reprezentacije-v1/inventar"/f if f=="corpus_environment.csv" else HERE/"ulazi"/f
                if (ext/f).read_bytes()!=ref.read_bytes():
                    raise ValueError(f)
            runner=ROOT/"benchmarks/baseline/offline"
            run(runner/"ponovi.py",ext/"50.csv","--archive",archive)
            run(runner/"uporedi.py",HERE/"ulazi/rekonstrukcije-50.csv",ext/"50.csv")
        print(f"Uspješno reprodukovano svih {len(expected_files)} izlaznih datoteka.")


if __name__=="__main__":
    main()
