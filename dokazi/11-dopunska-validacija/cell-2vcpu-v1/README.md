# Provjera na izolovanoj dvojezgrenoj ćeliji (`eu-us-gac-2c`, 2 vCPU)

Ovaj paket sažima ciljanu hardversku provjeru alata Citracer i ključnih
fizičkih nalaza rada na zasebnoj sedmočvornoj ćeliji `eu-us-gac-2c`
(`7 × vhf-2c-2gb`: 2 vCPU, 2 GB RAM, AMS VPC; 1 GAC + 2 regiona EU i US s po
1 koordinatorom i 2 workera; PostgreSQL 18.4, Citus 14.0,
`max_parallel_workers_per_gather = 2`, bez regionalnog `auto_explain` logovanja)
nad determinističkim skupom od 1.000.000 događaja (`500.000` po regionu,
32 sharda po tabeli, 16/16 po workeru).

Svi sirovi tragovi čuvaju se lokalno izvan Gita (`local/cell-2vcpu-20261202/traces/`),
dok [`rezultati.json`](rezultati.json) sadrži kompletan, mašinski izveden sažetak.

## Sažetak pet ciljanih eksperimenata

| # | Eksperiment (šta novo provjerava 2 vCPU) | Ključni rezultat na 2 vCPU | Validacija |
| --- | --- | --- | --- |
| **E1** | Lokalni PostgreSQL paralelizam (`Gather Merge`, 2 radnika) i stvarni spill pri `work_mem = 1 MB` | Agregacija 500k redova: `588,4 ms` (serijski) → `315,5 ms` (`1,87×`, 2/2 radnika). Spill 300k redova: `288,8 ms` / `2.706` blokova (`HashAggregate`) → `239,1 ms` / `1.467` blokova (`Gather Merge`, radnik 0: `229`, radnik 1: `246`, lider: `992` blokova; bez višestrukog brojanja koje bi dalo `7.810` blokova) | 8/8 `valid=True`, `complete=True`, `0` problema |
| **E2** | Tekući primjer EU+US (`GAC join` naspram `Regional pushdown`) | `1.556,3 ms` (`9,15 MB`, `290.000` redova, `4.170` GAC temp blokova) → `351,6 ms` (`1,58 kB`, `22` reda, `0` temp blokova; `4,43×` brže, `5.778×` manje bajtova). Prosječna istovremenost radnih zadataka `6,39×` (vrh `14`), regionalno `1,97×–2,31×` | 6/6 `valid=True`, `complete=True`, `0 B` nepripisanog TCP-a |
| **E3** | H4 skriveni regionalni `repartition` (`Colocated` vs `Repartition` na EU) | Ispod identičnih `838 B` (`11` redova) na FDW granici: `145,1 ms` → `8.671,4 ms` (`59,8×` sporije), `31,97 MB` (`768/768` fragmenata, `38.149×` više od FDW izlaza), vršni upis pojedinačne koordinatorske faze `4.252` blokova (`34,83 MB`) i `94,2%` trajanja u pripremnom podplanu ($h_s$, raspon `94,00%–94,25%`) | 6/6 `valid=True`, `complete=True`, `0 B` nepripisanog TCP-a |
| **E4** | Upareni režijski trošak (6 ABBA blokova u izolaciji + 6 ABBA blokova uz 4 `pgbench` klijenta, bez reg. `auto_explain`) | Izolacija: medijan **`+7,47%`** (`2.508 → 2.674 ms`, u istom ili nižem opsegu od 1-vCPU `+11,58%`–`+12,17%`). Uz 4 `pgbench` klijenta: SQL `+11,45%` (`7,37 s` E2E), pozadinski TPS **`-5,28%`** (`12.627 → 11.927 TPS`), `p95` **`+0,063 ms`** (`0,544 → 0,607 ms`, `+13,46%` zbog niže 2-vCPU osnovice i prozora od 20 s) | 12/12 praćenih blokova `valid=True`, `complete=True`, `0` grešaka |
| **E5** | Izolacija praćenja na više jezgara (32-shardni upit tokom 8 s opterećenja `10` EU `pgbench` klijenata) | Tokom **`29.759`** konkurentnih pozadinskih EU upita (`3.722,6 TPS`, `0` grešaka), praćeni upit (`380,4 ms` izvršenja plana / `468,0 ms` klijentski) hvata tačno `1` regionalno izvršenje, `32/32` zadatka workera (`500.000` redova, `194 B` FDW), uz `7,06×` prosječne istovremenosti (vrh `14`) i `0` tuđih događaja | 1/1 `valid=True`, `complete=True`, `0` problema, `0 B` nepripisanog TCP-a |
