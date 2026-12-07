# Katalog eksperimenata o performansama

Vanjska arhiva razrješava se od korijena zadanog varijablom okruženja `CITRACER_ARCHIVE_ROOT`. U tabeli su navedena imena direktorija unutar podputanje `master-regimes-infra/generated/final-evidence/`, osim gdje je naznačen drugi korijen. [Manifest izvora](izvori.csv) navodi pojedinačne putanje i SHA-256 sume, pri čemu prazan `repo_path` označava datoteku koja se čita direktno iz arhive. [Vodič za poređenje](README.md) povezuje arhivska mjerenja s aktivnim kodom.

| Eksperiment | Šta se mjerilo i pod kojim uslovima | Rezultat i gdje ga naći |
| --- | --- | --- |
| `collector-clean-baseline-v1` | Četiri distribuirana SQL oblika u tri režima, pet blokova s restartom. | Primarna SQL polazna mjerenja. `main-01` sadrži prva dva potpuna bloka, potom pripremni prekid, a `continuation-01` preostala tri. `results-final` koristi svih 180 slotova. [Parovi](../../dokazi/01-tehnicka-validacija/collector-clean-baseline-v1/pairs.csv) |
| `collector-fdw-overhead-followup-v1` | Isti EU skup podataka uz promjenu broja redova kroz FDW ili računanja na GAC-u. Sedam mjerenih parova po obliku. | Sva tri oblika su završena. Za planiranje se koristi zaključani faktor 4696. Pojedinačna mjerenja nalaze se u `measurement/runs.json`. [Sažetak](../../dokazi/01-tehnicka-validacija/collector-fdw-overhead-followup-v1/summary.csv) |
| `collection-modes-v1` | Prikupljanje iz dnevnika i prikupljanje ekstenzijom uz regionalni `auto_explain`. | `main-02` predstavlja završeni slijed blokova sa 48 mjerenja i 24 zagrijavanja, dok je `main-01` prekinut prije prvog mjerenja. [Protokol](../../dokazi/01-tehnicka-validacija/collection-modes-v1/PROTOCOL.md) i [svako izvršenje](../../dokazi/01-tehnicka-validacija/collection-modes-v1/data/samples.csv) |
| `collector-overhead-v1` | Ekstenzija 0.7.0 učitana u obje grane, osam oblika, tri zagrijavanja i 20 opažanja po grani i obliku. Isti paket obuhvata odvojeni `pgbench` i offline eksperiment. | 368 izvršenja s uključenim zagrijavanjima i 184 snimka. `main/runs.json` čuva redoslijed. [SQL](kolektor/v1.csv), [pgbench](konkurencija/pgbench.csv), [offline uzorak](offline/uzorci.csv) |
| `collector-overhead-architecture-v2` | Ekstenzija 0.10.0, osam oblika uparenih s prvom serijom i četiri dodatna oblika. Jedno zagrijavanje i pet opažanja po grani i obliku. | Sva 72 potpuna snimka. Medijan promjene režijskog troška u osam oblika iznosio je +5,43 procentna poena, a jedan oblik je prešao prag od 10 poena. Po izvornom protokolu puni panel nije ponavljan. [Oba apsolutna trajanja i promjene](kolektor/v1-v2.csv) |
| `collector-memory-repair-v1` | RSS i swap procesa koji zapisuje događaje nakon što je GAC proces ugašen zbog nedostatka memorije, uz kontrole rada i mirovanja nakon popravke. | Regionalni procesi prije popravke imali su oko 1,3 GiB RSS i 6 GiB swapa po procesu, dok je GAC već bio restartovan. Za poređenje memorije čita se kolona `baseline_note`. [Tabela po čvoru](kolektor/writer-memorija.csv) |
| `collector-overhead-memory-repair-v3` | Dva pokušaja ponavljanja osam SQL oblika uz granice resursa. | Oba pokušaja su zaustavljena. Samo tri oblika ispunjavaju kriterije za djelimično poređenje. [Status svakog oblika](kolektor/v3-obuhvat.csv) |
| `collector-overhead-current-v1` | Puno snimanje i neaktivna instalacija uz isti regionalni `auto_explain`, nakon ujednačavanja builda na svim čvorovima. | Četiri od pet oblika su završena. Za spajanje s preraspodjelom sačuvana su tri mjerena para do prekida zbog memorijskog pritiska. Za konačnu procjenu tog oblika koristi se kasniji `collector-clean-baseline-v1`. [Četiri rezultata](kolektor/current-v1.csv) |
| `collector-overhead-duration-v1` | Tri nivoa GAC računanja s kontrolom fizičkog rada, po pet mjerenja po grani i nivou. | Dodatak iznosi redom 1,315, 1,319 i 3,558 s. Datoteka `results/timings.csv` sadrži pojedinačna izvršenja. [Poređenje](kolektor/trajanje.csv) |
| `collector-long-query-shapes-v1` | Četiri lokalna plana, tri režima i po pet mjerenja po ćeliji. Mjeri se SQL nakon uspostave konekcije. | Složeniji dugi plan sa devet operatora imao je dodatak od 4,123 s. Kod dugog plana sa dva operatora uparene razlike mijenjaju predznak. [Rezultati](kolektor/operatori.csv) |
| `citracer/experiments/collector-hotpath-probe-v1` u arhivi | Isti lokalni `generate_series` na GAC-u i workeru, tri režima i pet blokova. SQL tajmer, `64 MB` za `work_mem`, JIT i paralelizam su isključeni. | Ciljana proba mjerenja vremena po operatoru. `probe.json` sadrži pojedinačna mjerenja, a `summary.json` obračun. |
| `citracer/experiments/tracer-overhead-v1` u arhivi | Rano prikupljanje iz dnevnika, pet opažanja po grani. Mjera je `Actual Total Time` korijenskog GAC operatora. | Pomaže pri tumačenju ranijih nalaza. Izvorni `README.md` dokumentuje užu vremensku granicu. |
| `citracer/experiments/concurrency-isolation-v1` u arhivi | Dva različita istovremeno snimljena upita, provjera pripadnosti zadataka svakom tragu. | Završna provjera razdvaja dva skupa od po 128 zadataka. `isolation-summary.json` služi za provjeru ispravnosti pri izmjenama u konkurentnom snimanju. Za propusnost drugih klijenata koristi se `pgbench` panel. |

Za tehničku reprodukciju glavnog SQL rezultata dovoljan je offline prolaz kroz oba sačuvana pokušaja. Iz arhivskog checkouta pokreću se sljedeće naredbe:

```sh
cd "$CITRACER_ARCHIVE_ROOT/citracer"
paket=../master-regimes-infra/generated/final-evidence/collector-clean-baseline-v1
izlaz=$(mktemp -d)/rezultat
python3 -B experiments/collector-clean-baseline-v1/analyze.py \
  "$paket/main-01" --continuation "$paket/continuation-01" --out "$izlaz"
cmp "$izlaz/data/pairs.csv" "$paket/results-final/data/pairs.csv"
cmp "$izlaz/data/summary.json" "$paket/results-final/data/summary.json"
```
