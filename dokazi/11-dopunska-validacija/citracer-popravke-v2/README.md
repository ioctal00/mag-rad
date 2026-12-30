# Verifikacija egzaktnih brojača redova, filtera i FDW dohvata (`citracer-popravke-v2`)

Ovaj paket dokumentuje dvije ciljane inženjerske popravke u ekstenziji
`citracer_pg` i Python sloju obračuna (`plan_rows.py`, `local_processing.py`,
`logical.py`, `boundary_accounting.py`, `trace_ir.py`, `physical_trace_view.py`),
kompilirane i verifikovane uživo na sedmočvornoj ćeliji `eu-us-gac-2c`
(PostgreSQL 18.7, Citus 14.0, `citracer_pg.so` SHA-256
`6e7a4c802a74dc66e84814629a67ffe4439c45c83b1cb22f2c7f56e9c638ac73`).

## Sažetak popravki i živih sondi

| Sonda | Ograničenje prije popravke | Primijenjena popravka | Verifikacija uživo (PG 18.7) |
| --- | --- | --- | --- |
| **Sonda A (4.1)** — 1.000-petljasti `LATERAL` sken (1 emitovan, 400 filtriranih redova) | PostgreSQL `EXPLAIN (ANALYZE, FORMAT JSON)` zaokružuje `Actual Rows` na 2 decimale (`0,00`) i `Rows Removed by Filter` na cijeli broj po petlji (`0`), pa naivni proizvod s petljama daje `0` emitovanih i `0` filtriranih redova (100% greška) | Službeni PG 18 `explain_per_node_hook` u `event.c` direktno očitava nezaokružene zbirove `ntuples`, `nloops`, `nfiltered1`, `nfiltered2` iz `PlanState->instrument` (i `worker_instrument` preko `InstrAggNode`) i upisuje `Citracer Exact Rows`, `Citracer Exact Loops` i `Citracer Exact Rows Removed by Filter`; `plan_rows.py` koristi egzaktne brojače uz povratnu kompatibilnost | `Actual Rows = 0,0`, `Rows Removed by Filter = 0` (PG JSON) → **`Citracer Exact Rows = 1`**, **`Citracer Exact Loops = 1.000`**, **`Citracer Exact Rows Removed by Filter = 400`** (`0%` greške, `valid = true`) |
| **Sonda B (4.2)** — 20-petljasti `SubPlan` nad `postgres_fdw` (`fetch_size = 1.000`, 100 redova) | Omjer $C / (K_f \cdot S_f)$ koristi emitovane redove operatora $C$ koji uključuju lokalna ponovna skeniranja bafera, pa može premašiti `1,0` (`2.000 / 1.000 = 2,00`) | `fdw_network.c` broji stvarno dohvaćene redove preko mreže (`fetched_rows` iz `scan_state->num_tuples`) i lokalna ponovna skeniranja bafera bez zatvaranja kursora (`local_rescan_count`); TIR i obračun razdvajaju `fetch_utilization = fetched_rows / (K_f · S_f) <= 1` od `replay_factor = C / fetched_rows` | `C = 2.000`, `K_f = 1`, `S_f = 1.000`, `fdw_bytes = 1.431 B`, **`0 B` nepripisanog TCP-a**, **`fetched_rows = 100`**, **`local_rescan_count = 19`** (`rescan_count = 20`), **`fetch_utilization = 0,10`** (naspram naivnih `2,00`), **`replay_factor = 20,0`** (`valid = true`) |
| **Sonda C (regresija)** — Distribuirani EU+US pushdown preko svih 7 čvorova | Provjera da nove kuke i brojači ne narušavaju distribuiranu korelaciju niti obračun | Puna distribuirana verifikacija na `eu-us-gac-2c` | **392/392 operatora** nose egzaktne brojače, `valid = true`, `issue_count = 0`, **`0 B` nepripisanog TCP-a**, `fetched_rows = fdw_emitted_rows = 11` po regionu, `local_rescan_count = 0`, `replay_factor = 1,0` |

## Datoteke

- [`rezultati.json`](rezultati.json) — mašinski izlaz sve tri žive sonde, SQL upiti,
  `run_id` zapisi i SHA-256 suma aktivne biblioteke `citracer_pg.so`.
- Sirovi tragovi sve tri sonde čuvaju se lokalno van Gita pod
  `local/citracer-popravke-v2/`.
