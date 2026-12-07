# Dopuna overhead mjerenja

Ovaj paket odgovara na dva pitanja: koliko košta cijeli dijagnostički paket
prema bazi bez dodatne dijagnostike i koliki je dodatak baš za repartition
JOIN. Ne dopunjava H1–H4 novim eksperimentima.

**Mjerenje je završeno.** [Rezultat](results/README.md) razdvaja ukupan
dodatak prema čistoj osnovi i aktivaciju Citracera na izvornoj instalaciji.
Svih 120 mjerenih izvršenja i 60 zagrijavanja je sačuvano bez zamjene.
Poređenje za repartition ima deset novih parova.

1. [Protokol](PROTOCOL.md) određuje tri uslova, pet restartnih blokova,
   mjernu granicu i pravila prihvatanja prije glavnog mjerenja.
2. [Runner](run.py) koristi postojeće SQL-ove i podatke. Čuva svaki pokušaj
   te nakon probe vraća postavke i servise.
3. [Analiza](analyze.py) odbija nepotpune glavne pokušaje, gubitke događaja,
   različite rezultate i nedostajuća ponavljanja.
4. [Testovi](test_experiment.py) provjeravaju pravila obračuna i zaštite.

Sirovi dokazi ostaju u lokalnom infrastrukturnom paketu
`generated/final-evidence/collector-clean-baseline-v1/`. Njegovi tehnički
pokušaji nisu mjereni uzorci glavnog rezultata. Stara prekinuta proba ostaje
u `collector-overhead-current-v1/recovery/` i ne dopunjava nove parove.

Glavna serija ima [dokumentovan tehnički nastavak](CONTINUATION.md) nakon
prva dva potpuna bloka. Preostali blokovi ne ponavljaju završena mjerenja.
Konačna analiza mora prihvatiti svih 180 izvornih slotova, a status starog
pokušaja ostaje sačuvan.

## Reprodukcija

```bash
python3 -B experiments/collector-clean-baseline-v1/run.py --technical --out /novi/tehnicki-pokusaj
python3 -B experiments/collector-clean-baseline-v1/run.py --out /novi/glavni-pokusaj
python3 -B experiments/collector-clean-baseline-v1/analyze.py /zavrseni/glavni-pokusaj --out /novi/offline-izlaz
python3 -B -m unittest discover -s experiments/collector-clean-baseline-v1 -p 'test_*.py'
```

Prve dvije naredbe mijenjaju i restartuju aktivnu infrastrukturu. Potrebni
su slobodni čvorovi i prethodna provjera infrastrukturnog okruženja.
Posljednje dvije naredbe su offline.

Za reprodukciju baš objavljenog rezultata koristiti oba postojeća paketa,
bez novog SQL-a:

```bash
python3 -B experiments/collector-clean-baseline-v1/analyze.py \
  ../master-regimes-infra/generated/final-evidence/collector-clean-baseline-v1/main-01 \
  --continuation ../master-regimes-infra/generated/final-evidence/collector-clean-baseline-v1/continuation-01 \
  --out /tmp/collector-clean-replay
```

Četiri oblika pokrivaju count pushdown, FDW tok, GAC finalizaciju i
repartition JOIN. Stari red `regional_finalize` nije dodat kao peti oblik
jer je njegov provjereni plan također GAC agregacija, ne zasebna
koordinatorska finalizacija. SQL odabranih oblika nije mijenjan.

Mašinski podaci su u `results/data/`, a generisane LaTeX tabele u
`results/latex/`. Svi procenti su opis ovog panela, ne univerzalna granica
za workloadove ili nove hardverske postavke. Mjerna granica je SQL klijent,
ne trajanje cijele pripreme i rekonstrukcije traga.

[Završni nezavisni pregled](results/data/postflight.json) potvrđuje vraćene
servise, efektivne postavke i prazne podrazumijevane trace identitete na
svih deset čvorova. To je provjera vraćenog stanja, ne dodatno mjerenje
SQL-a.
