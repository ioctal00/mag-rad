# Dopunska inženjerska verifikacija popravki Citracera (`citracer-popravke-v1`)

Ovaj paket dokumentuje duboku dijagnostiku i otklanjanje popravljivih ograničenja
sistema Citracer uočenih tokom ranijih validacijskih kampanja, uz ponovljena
mjerenja uživo na istom desetočvornom klasteru (`eu-us-apac-gac-vps`,
PostgreSQL 18.4, Citus 14.0.1, `citracer_pg.so` SHA-256
`c07848fd37af4d8a7ef7e273213cdb82b933feba067c326dbb42640168329c1c`).

## Sažetak otklonjenih problema i provjere uživo

| Slučaj | Ranije stanje | Uzrok | Primijenjena popravka | Verifikacija uživo nakon popravke |
| --- | --- | --- | --- | --- |
| `fdw_large` (fine izvršne segmente) | 2.306 odbačenih od 6.402 poziva na `eu-coord-1` | Fiksni strop od 4.096 segmenata u `citracer_pg.h` | Podignut strop na 65.536 uz postojeću lijenu alokaciju od 16 segmenata | **6.402 od 6.402 segmenata** (`dropped_segment_count = 0`, `complete = true`, `issue_count = 0`, 16,07 s) |
| Izvorni `Q2` (TCP pripisivanje i spajanje traga) | 58.282 B nepripisanih TCP bajtova; 1.273 validacijska problema (nepotpun trag) | `citracer_rescan_foreign_scan` nije očitavao `TCP_INFO` pri zatvaranju kursora; `match_dispatches` forsirao 1-na-1 spajanje | `TCP_INFO` uzorkovanje na aktivnom `ReScan` dijeljene veze; jednosesijsko 1-prema-N spajanje kursora u `logical.py` i obračun bez dvostrukog brojanja | **2 od 2 potpuna i valjana traga** (`issue_count = 0`, 27 od 27 FDW grana, 1.294 regionalna izvršenja, 1.654 zadatka, **0 B nepripisanih TCP bajtova** od 29,87 MB, `reconciliation = consistent`, TIR 27/27, PTV 27/27) |
| Izvorni `Q16` | Potpun trag (2,07–2,54 s) | Regresijska provjera nakon popravke `ReScan` | — | **Potpun i valjan trag** (`issue_count = 0`, 9 od 9 FDW grana, 144 zadatka, 21,34 MB, **0 B nepripisanih TCP bajtova**, 2,15 s) |
| Izvorni `Q17` | 733.056 B nepripisanih TCP bajtova; limit 4.096 na 9 čvorova | Isti `ReScan` TCP propust; korelisani podupit proizvodi 15.939 ponovnih skeniranja × 16 shardova = **255.120 worker zadataka** (~1,7 GB sirovog JSON-a) | `ReScan` TCP fix + podignute zadane granice `max_window_events = 16.384` i `spool_max_files = 16.384` | **0 B nepripisanih TCP bajtova** (229.143.111 B na 9 grana kroz 15.939 ponovnih skeniranja); netrasirana PostgreSQL kontrola (`citracer.enabled = off`) traje **176,71 s** (naspram 211,45 i 215,57 s praćeno); memorijske i diskovne zaštite (`16.384` događaja / `64 MiB` agent limit) sprječavaju iscrpljivanje 2 GiB čvorova |
| Izvorni `Q20` i `Q21` | Istek roka (600 i 1.800 s) | Planer `postgres_fdw` bira korelisano ugniježđeno spajanje (`Q20`: procjena troška 96,26 mlrd; `Q21`: procjena 1,37 mlrd redova u `Nested Loop`) | Kontrolno izvršenje uz potpuno isključen Citracer (`citracer.enabled = off`, `statement_timeout = 120s`) | **Oba upita ističu i bez Citracera** (`Q20`: 120,18 s, `Q21`: 121,04 s), čime je dokazano da uzrok leži u planu PostgreSQL-a preko stranih particija, dok ekvivalentni skupovni oblici završavaju za 6,67–6,97 s (`Q20`) i 3,73–3,89 s (`Q21`) uz potpune tragove |

## Datoteke

- [`rezultati.json`](rezultati.json) — potpuni numerički sažetak, ID-ovi izvršenja,
  SHA-256 sume arhiva i tragova, `EXPLAIN` procjene i verifikacija obnove
  klastera (0 padova PostgreSQL-a na svih 10 čvorova).
- Puni sirovi paketi (`capture.tar.gz` i `trace.json`, ~550 MB) čuvaju se lokalno
  van Gita pod `local/citracer-popravke-20261202/`.
