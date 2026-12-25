#!/usr/bin/env python3
"""Izvršava notebooke u ovom direktoriju i upisuje stvarne izlaze nazad u .ipynb.

Ne treba Jupyter. Dovoljni su Python 3, pandas, numpy, matplotlib i Pillow.

    python3 evaluacija/pokreni_evaluaciju.py            # izvrši, provjeri i upiši izlaze
    python3 evaluacija/pokreni_evaluaciju.py --provjeri # izvrši, provjeri i potvrdi svježinu izlaza

Svaka kodna ćelija izvršava se redom u svježem prostoru imena. Hvataju se
ispis (stdout), vrijednost posljednjeg izraza (tekst i HTML tabela) i sve
matplotlib slike (PNG). Skripta takođe provjerava SHA-256 sume u podaci/SHA256SUMS
i očekivani broj provjera po notebooku. Ako ijedna ćelija ili provjera padne,
skripta staje s greškom i ne mijenja nijedan fajl.
"""
from __future__ import annotations

import ast
import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import time
import traceback
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message="Unable to import Axes3D")
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

plt.show = lambda *args, **kwargs: None  # slike se hvataju nakon svake ćelije

OVDJE = Path(__file__).resolve().parent
OCEKIVANE_PROVJERE = {
    "01_h4_skriveni_rad.ipynb": 9,
    "02_h1_profil_omjera.ipynb": 38,
    "03_h2_prototipovi.ipynb": 41,
    "04_h3_prenos_i_granice.ipynb": 38,
}


def provjeri_sha256_podataka() -> int:
    """Provjeri SHA-256 kontrolne sume svih ulaznih fajlova u podaci/SHA256SUMS."""
    podaci_dir = OVDJE / "podaci"
    manifest = podaci_dir / "SHA256SUMS"
    assert manifest.is_file(), f"Nedostaje {manifest}"
    provjereno = 0
    for linija in manifest.read_text(encoding="utf-8").splitlines():
        linija = linija.strip()
        if not linija:
            continue
        ocekivani, ime = linija.split(None, 1)
        putanja = podaci_dir / ime.strip()
        assert putanja.is_file(), f"Nedostaje ulazni fajl {putanja}"
        stvarni = hashlib.sha256(putanja.read_bytes()).hexdigest()
        assert stvarni == ocekivani, f"SHA-256 ne odgovara za {ime}: {stvarni} != {ocekivani}"
        provjereno += 1
    return provjereno


def izvrsi_celiju(izvor: str, prostor: dict, broj: int) -> list[dict]:
    """Izvrši jednu kodnu ćeliju i vrati izlaze u nbformat 4 obliku."""
    stablo = ast.parse(izvor, filename=f"<ćelija {broj}>")
    zadnji = None
    if stablo.body and isinstance(stablo.body[-1], ast.Expr):
        zadnji = ast.Expression(stablo.body.pop().value)
        ast.fix_missing_locations(zadnji)
    ispis = io.StringIO()
    vrijednost = None
    with contextlib.redirect_stdout(ispis):
        exec(compile(stablo, f"<ćelija {broj}>", "exec"), prostor)
        if zadnji is not None:
            vrijednost = eval(compile(zadnji, f"<ćelija {broj}>", "eval"), prostor)

    izlazi: list[dict] = []
    if ispis.getvalue():
        izlazi.append({"output_type": "stream", "name": "stdout", "text": ispis.getvalue().splitlines(keepends=True)})
    for br in plt.get_fignums():
        slika = plt.figure(br)
        png = io.BytesIO()
        slika.savefig(png, format="png", dpi=150, bbox_inches="tight", facecolor="white", metadata={"Software": None})
        plt.close(slika)
        izlazi.append({
            "output_type": "display_data",
            "data": {"image/png": base64.b64encode(png.getvalue()).decode("ascii"), "text/plain": ["<Figure>"]},
            "metadata": {},
        })
    if vrijednost is not None:
        podaci = {"text/plain": repr(vrijednost).splitlines(keepends=True)}
        if hasattr(vrijednost, "_repr_html_"):
            html = vrijednost._repr_html_()
            if html:
                podaci["text/html"] = html.splitlines(keepends=True)
        if hasattr(vrijednost, "_repr_png_"):
            png_podaci = vrijednost._repr_png_()
            if png_podaci:
                podaci["image/png"] = base64.b64encode(png_podaci).decode("ascii")
                velicina = getattr(vrijednost, "size", None)
                podaci["text/plain"] = [f"<Image {velicina[0]}x{velicina[1]}>" if velicina else "<Image>"]
        izlazi.append({"output_type": "execute_result", "data": podaci, "metadata": {}, "execution_count": broj})
    return izlazi


def izvrsi_notebook(putanja: Path) -> tuple[dict, int, int]:
    """Izvrši sve kodne ćelije. Vraća (notebook s izlazima, broj ćelija, broj provjera)."""
    nb = json.loads(putanja.read_text(encoding="utf-8"))
    prostor: dict = {"__name__": "__main__"}
    broj = 0
    for celija in nb["cells"]:
        if celija["cell_type"] != "code":
            continue
        broj += 1
        izvor = "".join(celija["source"])
        try:
            celija["outputs"] = izvrsi_celiju(izvor, prostor, broj)
        except Exception:
            plt.close("all")
            print(f"\nGREŠKA u {putanja.name}, kodna ćelija {broj}:\n", file=sys.stderr)
            print(izvor, file=sys.stderr)
            traceback.print_exc()
            raise SystemExit(1)
        celija["execution_count"] = broj
    return nb, broj, len(prostor.get("PROVJERE", []))


def main() -> None:
    samo_provjera = "--provjeri" in sys.argv[1:]
    os.chdir(OVDJE)  # notebooki čitaju podatke relativno: podaci/...
    broj_ulaza = provjeri_sha256_podataka()
    print(f"OK  podaci/SHA256SUMS: {broj_ulaza}/{broj_ulaza} fajlova")
    notebooki = sorted(OVDJE.glob("*.ipynb"))
    if not notebooki:
        raise SystemExit("Nema .ipynb fajlova u " + str(OVDJE))
    pocetak = time.time()
    rezultati = []
    zastarjeli = []
    for putanja in notebooki:
        stari_tekst = putanja.read_text(encoding="utf-8")
        nb, celija, provjera = izvrsi_notebook(putanja)
        ocekivano = OCEKIVANE_PROVJERE.get(putanja.name)
        if ocekivano is not None and provjera != ocekivano:
            raise SystemExit(
                f"GREŠKA u {putanja.name}: izvršeno {provjera} provjera, očekivano {ocekivano}."
            )
        novi_tekst = json.dumps(nb, ensure_ascii=False, indent=1) + "\n"
        if samo_provjera and novi_tekst != stari_tekst:
            zastarjeli.append(putanja.name)
        rezultati.append((putanja, novi_tekst))
        print(f"OK  {putanja.name}: {celija} kodnih ćelija, {provjera} provjera brojeva iz rada")
    if samo_provjera:
        if zastarjeli:
            raise SystemExit(
                "ZASTARJELI IZLAZI u .ipynb: "
                + ", ".join(zastarjeli)
                + ". Pokrenite `python3 evaluacija/pokreni_evaluaciju.py` za osvježavanje."
            )
    else:
        for putanja, novi_tekst in rezultati:
            putanja.write_text(novi_tekst, encoding="utf-8")
        print("Izlazi su upisani u .ipynb fajlove.")
    print(f"Gotovo za {time.time() - pocetak:.1f} s.")


if __name__ == "__main__":
    main()
