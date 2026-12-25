# Polazna mjerenja za optimizaciju Citracera

Mjerenje od 29. 11. 2026. ponavlja FDW tok i završnu GAC agregaciju uz 12 uparenih blokova po scenariju. U svakom konkurentnom prozoru od 30 s izvršava se tačno jedan ciljni upit. Detalji se nalaze u [protokolu uparenog mjerenja](../rezijski-trosak-upareni/PROTOKOL.md) i [rezultatima po bloku](../../dokazi/08-revizija/rezultati/trosak-novi-parovi.csv).

Procjenu je najjasnije započeti od dijela procesa koji se mijenja. Za PostgreSQL ekstenziju mjeri se vrijeme SQL klijenta. Za rekonstrukciju mjeri se obrada istih datoteka. Za uticaj na druge korisnike mjere se njihove transakcije dok eksperiment traje. Vrijeme od prijave upita kontroleru do dostupnosti posljednjeg artefakta zahtijeva zaseban početni i završni događaj.

| Pitanje | Otvoriti prvo | Jedinica poređenja |
| --- | --- | --- |
| Koliko snimanje produžava ciljni upit? | [Protokol](sql/PROTOCOL.md), [četiri SQL upita](sql/queries/), [katalog upita](../KATALOG-UPITA.md), [parovi](../../dokazi/01-tehnicka-validacija/collector-clean-baseline-v1/pairs.csv) | Isti SQL, blok i ponavljanje, razlika u ms |
| Gdje se vidi trošak većeg toka podataka? | [Tri FDW upita](fdw/queries/), [zaključane formule i otisci](fdw/locked-queries.json), [rezultat](../../dokazi/01-tehnicka-validacija/collector-fdw-overhead-followup-v1/summary.csv) | Isti EU podaci i plan, aktivno i neaktivno snimanje |
| Trpe li drugi klijenti? | [Ponavljanja pgbencha](konkurencija/ponavljanja.json), [sažetak](konkurencija/pgbench.csv) | TPS i latencija pozadinskih transakcija po prozoru od 60 s |
| Je li ubrzana obrada sačuvanog traga? | [50 arhivskih ulaza](offline/uzorci.csv), [mjerenje monorepa prije optimizacije](offline/monorepo-prije.csv), [uslovi](offline/README.md) | Jedan proces po ulazu, vrijeme u ms i vršni RSS u KiB |
| Šta je već pokušano i šta je prekinuto? | [Katalog eksperimenata](KATALOG.md), [izvori i SHA-256](izvori.csv) | Imenovani paket, verzija, obuhvat i status pokušaja |

## Glavni SQL rezultat

Svaka vrijednost predstavlja medijan **deset mjerenih izvršenja**, raspoređenih u pet restartnih blokova. Jedno mjerenje pokriva životni vijek procesa `psql` s potpunim čitanjem rezultata. Priprema kontrolera, preuzimanje i rekonstrukcija traga odvijaju se izvan te granice. Podaci za računanje razlika, odstupanja, raspona i potpisa rezultata dostupni su u [izvornom sažetku](../../dokazi/01-tehnicka-validacija/collector-clean-baseline-v1/summary.json).

| Upit | Bez dodatne dijagnostike (ms) | Instaliran, neaktivan (ms) | Puno snimanje (ms) |
| --- | ---: | ---: | ---: |
| Regionalno spušteno brojanje (`sql:three-region-count`) | 335,73 | 428,82 | 679,46 |
| FDW tok kroz tri regiona (`sql:large-fdw-flow`) | 1.733,42 | 1.793,66 | 2.374,64 |
| Završna GAC agregacija (`sql:gac-heavy-finalization`) | 2.217,31 | 2.323,28 | 2.913,27 |
| Nekolocirano EU spajanje (`sql:reshuffle-join`) | 56.192,21 | 54.577,05 | 85.015,16 |

Za cijenu aktivacije koristi se razlika `full - idle`, a za cijenu čitave dijagnostičke instalacije razlika `full - clean`. U čistom režimu serveri su ponovo pokrenuti bez dijagnostičkih biblioteka. U učitanom režimu ostaje regionalni `auto_explain`, a puno snimanje uključuje vremena operatora, brojače bafera, izvršne intervale i TCP mjerenje na GAC-u. CSV datoteka parova ima 80 redova jer svako od 40 punih mjerenja ulazi u dva poređenja. Izvorni raspored ima 120 mjerenih izvršenja i 60 zagrijavanja, a tačan redoslijed i sesijski `work_mem` nalaze se u [rasporedu izvođenja](sql/schedule.json).

Topologija je imala jedan GAC, koordinatore EU, US i APAC te po dva workera u svakom regionu. EU tabela događaja imala je 6.400.000 redova, a US i APAC po 200.000. SQL sesija na GAC-u koristila je `4 MB` parametra `work_mem`, osim završne agregacije koja koristi `64 kB`. Regionalni čvorovi imali su `64 kB`. WAN kašnjenje i raspodjela podataka ostaju isti kroz sve uslove. Upit s preraspodjelom pristupa EU pogledu iz GAC FDW sheme. Pri provjeri preduslova odvojeno se provjeravaju regionalna definicija pogleda i njegova dostupnost s GAC-a. Prateće specifikacije čuvaju [podaci po regionima](sql/dataset-before.json), [postavke po čvorovima](sql/environment-before.json) i [definicija regionalnog pogleda](sql/created-view.sql).

U početnim i završnim otiscima oba pokušaja svih deset čvorova ima SHA-256 ekstenzije `4829f5858781532c5de3e3abc49c43203155f834fa06b8d7d52dc7701b0102b8`. U vanjskoj arhivi oba pokušaja čuvaju `plans-before/`, `phases/`, `records/`, `runs.json` i datoteke obnove pod podputanjom `master-regimes-infra/generated/final-evidence/collector-clean-baseline-v1/`. Ishod provjere nakon kampanje zabilježen je u [zapisu obnove](../../dokazi/01-tehnicka-validacija/collector-clean-baseline-v1/postflight.json).

## FDW i konkurentno opterećenje

FDW dopuna sadrži sedam mjerenih parova po obliku. Oba režima imaju učitanu ekstenziju i regionalni `auto_explain`. GAC je koristio `64 MB` za `work_mem`, isključen JIT i paralelizam te sinhroni FDW s opcijom `fetch_size` jednakom 1000, dok je EU zadržala `64 kB`. Aktivacija snimanja dodala je **553 ms** razlici medijana kod 512.000 redova, **5.958 ms** kod 6.400.000 redova i **780 ms** uz dodatno računanje nad prvobitnih 512.000 redova. Za veći tok medijan uparenih razlika iznosi 5.799 ms, pri čemu je jedan od sedam parova imao kraće izvršavanje uz uključeno snimanje. Detalji se nalaze u [FDW protokolu](fdw/protocol.json) i [rezultatima s rasponima](../../dokazi/01-tehnicka-validacija/collector-fdw-overhead-followup-v1/summary.csv).

Historijski `pgbench` pokretao je `SELECT count(*) FROM pg_catalog.pg_class` na GAC-u kroz četiri klijenta i četiri niti. Svaki režim ima tri prozora od 60 s. Medijani propusnosti bili su **7.254 TPS** bez učitane ekstenzije, **7.011 TPS** s neaktivnom ekstenzijom i **6.596 TPS** uz konkurentni snimljeni OLAP upit. Posljednji uslov dodaje i sam OLAP upit, pa se za izolovanje uticaja snimanja pod opterećenjem dodaje isti konkurentni OLAP bez snimanja, uz isti intenzitet saobraćaja. Pritom se bilježe trajanje ciljnog upita, broj pozadinskih transakcija, broj grešaka i njihova 95. percentilna latencija. Polazne postavke i opažanja čuvaju [protokol prve serije](kolektor/v1-protokol.yml) i [mjerenja po ponavljanju](konkurencija/ponavljanja.json).

## Poređenje prije i poslije izmjene

1. Prije prve izmjene bilježe se commit, stanje radnog stabla i tačan build. Za online eksperiment čuvaju se SHA-256 instalirane biblioteke i verzije servisa na čvorovima. Arhivski otisak opisuje staru instalaciju, pa se za tvrdnju o ubrzanju izabrani panel ponavlja na polaznom i izmijenjenom buildu pod istim uslovima.
2. Za SQL se ponavljaju isti tekst, potpuni čitač i potpis rezultata, raspored blokova i zagrijavanja. Provjeravaju se kardinalnosti, shardovi, pogledi, postavke sesije i uloge te efektivni preload. Plan se čuva kako bi se potvrdio očekivani fizički rad. Za prekinute pokušaje i povratak početnog stanja koristi se [protokol serijskih kampanja](../README.md#protokol-serijskih-kampanja).
3. Zadržavaju se pojedinačna opažanja. Prikazuju se trajanja oba builda, uparena ušteda u ms, raspon i broj parova u kojima se predznak ponavlja. Prati se i promjena neaktivnog vremena jer ona utiče na procentualni režijski trošak. Pri maloj razlici ponavljaju se isti blokovi s obrnutim redoslijedom buildova. Rezultati s nepotpunim tragom, gubitkom događaja ili drugačijim rezultatom čuvaju se uz razlog isključenja iz poređenja.
4. Za kontroler, preuzimanje, TIR i diferencijalno poređenje uspostavlja se mjerenje odgovarajuće faze na izvornom buildu prije izmjene. SQL latencija i trajanje rekonstrukcije služe kao zasebne kontrole, kako opisuju [upute za benchmarke](../README.md#mjerenje-performansi-i-konkurencije).

Iz korijena repozitorija provjeravaju se lokalni otisci. Ako je vanjska arhiva dostupna, druga naredba dodatno provjerava izvorne datoteke i svih 50 paketa, dok sirovi paketi ostaju u arhivi.

```sh
python3 benchmarks/baseline/provjeri.py
python3 benchmarks/baseline/provjeri.py --archive "$CITRACER_ARCHIVE_ROOT"
```
