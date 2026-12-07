# Protokol makro-kampanje od 500 mjerenja (`O1`, `h1-kampanja-500`)

Ovaj sažetak dokumentuje eksperimentalni sastav skupa **O1** iz Poglavlja 6 i Poglavlja 7 magistarskog rada, neposredno izveden iz zaključanog rasporeda kampanje (`izvrsenja.csv`, `profili.csv`, `ishod.json`).

## Ukupni obim

- **Mjerena izvršenja:** `500` (uz `11` pripremnih zagrijavanja izvan obračuna, ukupno `511` prihvaćenih izvršenja na kontroleru)
- **Različite SQL familije:** `31`
- **Različiti SQL tekstovi (`sql_sha256`):** `437` (`467` različitih parova SQL teksta i uslova okruženja)
- **Uslovi okruženja:** `13` (od toga `416` izvršenja na sintetičkoj shemi i `84` izvršenja nad podacima `TPC-H SF=1`)
- **Provjera ispravnosti:** `500` od `500` podudaranja s očekivanim kontrolnim SQL odgovorom (`0` odstupanja), `0` izgubljenih događaja na svih 10 čvorova, `500` od `500` potpun budžet korijena plana, `452` potpuna traga na licu mjesta i `48` spajanja s preraspodjelom (po `16` u `p1`, `p4` i `p16`) koja se determinističkom offline rekonstrukcijom istih sirovih paketa (`obnova-m16-manifest.csv`) sva `48/48` razrješavaju u potpune tragove (`500/500`, `24/24` radničkih planova i `0` parcijalnih spill metrika, bez promjene ijednog brojača `T_w`, `T_c` ili `D_rep`).

## Raspodjela po panelima i uslovima okruženja

| Panel | Uslovi okruženja | Mjerena izvršenja | Potpuni tragovi | Donja granica (preraspodjela) | Shema |
| --- | --- | ---: | ---: | ---: | --- |
| Osnovni panel obima i raspodjele | `p1` (96), `p4` (80), `p16` (80) | 256 | 208 | 48 | Sintetička |
| Lokalnost i raspored shardova | `lokalnost-rast` (16), `lokalnost-smjena` (16), `lokalnost-rub` (16) | 48 | 48 | 0 | Sintetička |
| Memorijski budžet (`work_mem`) | `memorija-m64k` (32), `memorija-s1m_h32m` (16) | 48 | 48 | 0 | Sintetička |
| FDW kursor i mreža (`tc netem`) | `fdw-osnova` (30), `fdw-kasnjenje` (15), `fdw-propusnost` (8), `fdw-obnova` (11) | 64 | 64 | 0 | Sintetička |
| Prenos i shardovi na `SF=1` | `sf1` (84: prenos 56, shardovi 16, dopuna 12) | 84 | 84 | 0 | `TPC-H SF=1` |
| **Ukupno** | **13 uslova okruženja** | **500** | **452** | **48** | **Sintetička + TPC-H** |

## Pregled 31 SQL familije

- **Osnovni panel (`p1`, `p4`, `p16`):** `prava` (64), `povrati` (64), `dnevnik` (64), `racuni` (64).
- **Lokalnost i shardovi:** `prijave` (12), `saldo` (12), `promet` (12), `zadnje` (12).
- **Memorija (`work_mem`):** `ha_grupisanje` (19), `wm_prozor` (12), `hj_spajanje` (11), `ct_materijalizacija` (5), `so_skupovna` (1).
- **FDW i mreža:** `protocni_tok` (26), `zavisni_lookup` (16), `blokirajuci_citus` (9), `korelisani_exists` (6), `lateral_limit` (5), `kasni_filter` (2).
- **Prenos i shardovi (`sf1`):** `orders` (11), `otprema` (8), `ponuda` (8), `part` (8), `povrat` (8), `rezerva` (8), `raspon` (8), `zamjena` (8), `prekid` (8), `customer` (3), `lineitem` (3), `partsupp` (3).
