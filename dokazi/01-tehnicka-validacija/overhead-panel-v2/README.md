# Panel režijskog troška sistema Citracer (`overhead-panel-v2`)

Ovaj dokazni podpaket sadrži izvorna mjerenja režijskog troška završne
implementacije sistema Citracer prikazana u Poglavlju 6 (odjeljak 6.4,
Slika 12) i Prilogu B (Tabele 30 i 31) magistarskog rada.

## Sadržaj paketa

- `sql-panel/` — uparena mjerenja na živom desetočvornom PostgreSQL/Citus
  klasteru bez `tc netem` kašnjenja (`idle` s učitanom ekstenzijom i
  neaktivnom atomičnom zastavicom naspram `full` punog Citracer praćenja) za
  četiri SQL oblika: `regional_pushdown` ($n = 3$), `fdw_flow` ($n = 3$),
  `fdw_large` ($n = 3$, 6,4 miliona redova) i `repartition` ($n = 2$), uz
  `preflight.json`, `postflight.json`, pojedinačne zapise (`records.json`) i
  agregirani `summary.json`.
- `gac-pgbench-confirm/` — potvrdna serija za `gac_finalize` ($n = 5$) i
  konkurentni `pgbench` na jednojezgrenom GAC čvoru (4 read-only klijenta nad
  sistemskim katalogom, prozori od 20 s, prosjek dvaju ponavljanja u režimima
  `quiet`, `IL` i `FL` uz `fdw_flow` u prednjem planu).
- `offline-50-bundles.csv` — trajanje (`elapsed_ms`), vršna memorija
  (`peak_rss_kib`) i kriptografski otisci obračuna (`account_sha256`) za
  potpunu offline rekonstrukciju i fizički obračun nad svih 50 arhiviranih
  paketa definisanih u `benchmarks/baseline/offline/uzorci.csv` (50/50
  identičan `account_sha256`).

## Ključne provjere potpunosti

- Na svih 10 čvorova `preflight.json` i `postflight.json` potvrđuju identičan
  SHA-256 ekstenzije `citracer_pg.so` (`3f06ae8f...`), `netem_count = 0` i
  `active_clients = 0`.
- Za svaki mjereni SQL oblik svi parovi (`idle` i `full`) imaju identičan
  `result_sha256`, `loss_observed = false` i `capture_quality = "complete"`.
- Kod `fdw_large` niz finih izvršnih segmenata doseže fiksno ograničenje od
  4.096 unosa po naredbi (`max_seg_calls = 6402`, `max_seg_dropped = 2306`),
  bez gubitka izvršenih planova ili događaja u dijeljenom redu.
