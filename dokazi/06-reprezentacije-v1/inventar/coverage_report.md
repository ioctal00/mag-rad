# Izvještaj inventara postojećih tragova i pokrivenosti režima

Ovaj izvještaj predstavlja strogo offline inventar svih postojećih Citracer tragova na disku (bez treniranja modela, bez izbora konačnih pokazatelja, bez izmjene `teorija/` i bez pokretanja infrastrukture). Svi podaci generisani su reproduktivno skriptom `build_inventory.py` direktno iz izvornih `trace-document.json(.gz)` arhiva.

## 1. Sažetak obuhvata: izvršenja, jedinstvena stanja, ponavljanja i semantičke SQL familije

Strogo razdvajanje ponavljanja istog stanja od stvarno nezavisnih semantičkih SQL familija sprječava prividno napuhavanje uzorka.

| Kampanja | Shema | Topologija | Izvršenja | Jedinstvena stanja | Medijan pon. | Sirovih `question_id` | Semantičkih SQL familija | Putanje | Putanje s >1 granom u istom regionu | Potpuni tragovi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `corpus` | `events` | `r3w2` | 1000 | 500 | 2 | 14 | 14 | 2080 | 224 | 996/1000 |
| `diff_loc` | `events` | `r1w2_single_region` | 40 | 8 | 5 | 2 | 2 | 40 | 0 | 40/40 |
| `formula` | `events` | `r3w2` | 108 | 36 | 3 | 3 | 2 | 216 | 0 | 108/108 |
| `h1_macro` | `events` | `r3w2` | 34 | 16 | 3 | 2 | 1 | 68 | 0 | 34/34 |
| `h1_physical` | `events` | `r3w2` | 108 | 36 | 3 | 4 | 4 | 216 | 0 | 108/108 |
| `h3_panel` | `events` | `r3w2` | 105 | 21 | 5 | 3 | 2 | 210 | 0 | 105/105 |
| `logistika` | `logistika` | `r3w2` | 54 | 36 | 1.5 | 12 | 12 | 108 | 0 | 54/54 |
| `mixture` | `events` | `r1w2_single_region` | 240 | 240 | 1 | 8 | 8 | 240 | 0 | 240/240 |
| `regime_sig_blind` | `events` | `r3w2` | 96 | 48 | 2 | 4 | 4 | 288 | 0 | 96/96 |
| `topology` | `events` | `r3w2s32,r3w6s32,r4w2s32` | 177 | 89 | 2 | 30 | 11 | 481 | 196 | 167/177 |
| **UKUPNO (deduplicirano)** | **2 sheme** | **4 topologije** | **1962** | **1030** | — | **82** | **54** | **3947** | **420** | **1948/1962** |

- **Greške čitanja / parsiranja:** 0 (svi pronađeni tragovi uspješno su pročitani).
- **Regionalna putanja != region:** čak **420 od 3947 putanja (10.6%)** pripada globalnim upitima koji otvaraju **više od jedne FDW grane prema istom regionu**, što direktno potvrđuje da jedinica analize mora biti regionalna izvršna putanja $p \in P(e)$, a ne region.

## 2. Matrica pokrivenosti opaženih kombinacija fizičkih mehanizama

Svaka oznaka je izvedena isključivo iz stvarno izvršenih planova i faza (nikad iz imena scenarija). Prikazane su (a) osnovne 4-bitne kombinacije **(repartition, worker_join, worker_spill, regional_spill)** po shemi i (b) pokrivenost `2 × 2 × 2` matrice **(repartition × mjesto agregacije × worker_spill)** koju traži predloženi faktorijalni okvir.

### 2.1. Sve opažene kombinacije `(repartition, worker_join, worker_spill, regional_spill)`

| Shema | Repartition | Worker JOIN | Worker spill | Reg. spill | Putanje | Jedinstv. stanja | Nezavisnih SQL pitanja | Kampanje |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `events` | 0 | 0 | 0 | 1 | 1954 | 424 | 37 | corpus, formula, h1_macro, h1_physical, h3_panel, mixture, regime_sig_blind, topology |
| `events` | 0 | 0 | 0 | 0 | 917 | 262 | 30 | corpus, diff_loc, formula, h1_macro, h1_physical, h3_panel, mixture, regime_sig_blind, topology |
| `events` | 0 | 1 | 0 | 1 | 227 | 85 | 8 | corpus, formula, mixture, regime_sig_blind |
| `events` | 0 | 1 | 0 | 0 | 153 | 65 | 8 | corpus, mixture, regime_sig_blind, topology |
| `events` | 1 | 1 | 1 | 1 | 151 | 48 | 6 | corpus, topology |
| `events` | 0 | 1 | 1 | 1 | 143 | 41 | 7 | corpus, h1_physical, mixture, regime_sig_blind |
| `events` | 0 | 0 | 1 | 1 | 114 | 38 | 6 | corpus, h1_physical, mixture |
| `events` | 1 | 1 | 1 | 0 | 70 | 7 | 1 | h3_panel |
| `events` | 0 | 0 | 1 | 0 | 49 | 19 | 7 | corpus, diff_loc, mixture, topology |
| `events` | 0 | 1 | 1 | 0 | 41 | 22 | 3 | corpus, mixture |
| `events` | 1 | 1 | 0 | 1 | 14 | 7 | 5 | corpus, topology |
| `events` | 1 | 1 | 0 | 0 | 6 | 3 | 1 | topology |
| `logistika` | 0 | 1 | 0 | 0 | 78 | 26 | 8 | logistika |
| `logistika` | 0 | 0 | 0 | 0 | 30 | 10 | 4 | logistika |

### 2.2. Aditivna `2 × 3 × 2` matrica po `state-path` jedinicama (`repartition × agg_locus × worker_spill`)

Zbir `state-path` jedinica je strogo aditivan; u zagradi su broj globalnih stanja (neaditivan jer heterogena stanja mogu doprinositi dvjema ćelijama) i broj semantičkih SQL familija. `WindowAgg` je odvojen od `Aggregate`/`Group` i ne ulazi u `regional`.

| Repartition | `agg_locus` | Worker spill | `events`: `state-path` (stanja / sem. fam.) | `logistika`: `state-path` (stanja / sem. fam.) | Status pokrivenosti |
|---|---|---|---:|---:|---|
| 0 | `regional` | 0 | 355 (249 / 17) | 36 (18 / 9) | obje sheme pokrivene |
| 0 | `regional` | 1 | 117 (89 / 12) | 0 (0 / 0) | samo events (FALI logistika) |
| 0 | `gac_only` | 0 | 960 (406 / 26) | 36 (18 / 9) | obje sheme pokrivene |
| 0 | `gac_only` | 1 | 33 (15 / 3) | 0 (0 / 0) | samo events (FALI logistika) |
| 0 | `none` | 0 | 303 (163 / 7) | 0 (0 / 0) | samo events (FALI logistika) |
| 0 | `none` | 1 | 23 (14 / 3) | 0 (0 / 0) | samo events (FALI logistika) |
| 1 | `regional` | 0 | 0 (0 / 0) | 0 (0 / 0) | PRAZNA ĆELIJA (nema nigdje!) |
| 1 | `regional` | 1 | 14 (7 / 1) | 0 (0 / 0) | samo events (FALI logistika) |
| 1 | `gac_only` | 0 | 3 (3 / 3) | 0 (0 / 0) | samo events (FALI logistika) |
| 1 | `gac_only` | 1 | 53 (32 / 3) | 0 (0 / 0) | samo events (FALI logistika) |
| 1 | `none` | 0 | 7 (7 / 2) | 0 (0 / 0) | samo events (FALI logistika) |
| 1 | `none` | 1 | 23 (16 / 2) | 0 (0 / 0) | samo events (FALI logistika) |

### 2.3. Pokrivenost neravnomjernosti (`ISF_W`), `WindowAgg`, `broadcast` i koegzistencije regionalnih mehanizama

| Shema | `ISF_W < 0,10` (low) | `0,10–0,35` (mod.) | `>= 0,35` (high) | `undef/miss` | `window_present` | `broadcast_present` | Putanje s >=2 reg. mehanizma |
|---|---:|---:|---:|---:|---:|---:|---:|
| `events` | 3189 | 180 | 446 | 24 | 28 | 52 | 617 |
| `logistika` | 107 | 1 | 0 | 0 | 18 | 0 | 0 |

## 3. Pregled kontrolisanih parova, ponavljanja i intervencija (`pair_manifest.csv`)

| Kampanja | Vrsta para | Promijenjeni faktor | Broj parova | Isti tip režima | Ista lokalnost | Isti `result_sha256` |
|---|---|---|---:|---:|---:|---:|
| `corpus` | `env_change` | `increase_fetch_size` | 5 | 5/5 | 5/5 | 5/5 |
| `corpus` | `intervention` | `increase_gac_work_mem` | 14 | 8/14 | 14/14 | 14/14 |
| `corpus` | `intervention` | `increase_regional_work_mem` | 21 | 10/21 | 10/21 | 21/21 |
| `corpus` | `intervention` | `mitigate_remote_path_bundle` | 6 | 6/6 | 6/6 | 6/6 |
| `corpus` | `intervention` | `regional_join_pushdown` | 3 | 0/3 | 0/3 | 3/3 |
| `corpus` | `intervention` | `regional_partial_aggregation` | 6 | 0/6 | 0/6 | 6/6 |
| `corpus` | `intervention` | `regional_prededuplication` | 4 | 0/4 | 0/4 | 4/4 |
| `corpus` | `intervention` | `regional_topk_candidates` | 4 | 0/4 | 3/4 | 4/4 |
| `corpus` | `intervention` | `remove_added_delay` | 5 | 5/5 | 5/5 | 5/5 |
| `corpus` | `intervention` | `remove_bandwidth_limit` | 7 | 7/7 | 7/7 | 7/7 |
| `corpus` | `intervention` | `use_colocated_distribution` | 31 | 0/31 | 0/31 | 31/31 |
| `corpus` | `locality_shift` | `disperse_hot_shards` | 20 | 2/20 | 4/20 | 20/20 |
| `corpus` | `repetition` | `none` | 500 | 499/500 | 478/500 | 497/500 |
| `diff_loc` | `intervention` | `worker_work_mem` | 6 | 0/6 | 0/6 | 0/6 |
| `diff_loc` | `locality_shift` | `worker_work_mem_swap` | 2 | 2/2 | 0/2 | 0/2 |
| `diff_loc` | `repetition` | `none` | 8 | 8/8 | 8/8 | 0/8 |
| `formula` | `env_change` | `data_scale` | 36 | 36/36 | 36/36 | 0/36 |
| `formula` | `env_change` | `fetch_size` | 18 | 18/18 | 18/18 | 18/18 |
| `formula` | `env_change` | `wan_delay_ms` | 18 | 18/18 | 18/18 | 18/18 |
| `formula` | `repetition` | `none` | 36 | 36/36 | 36/36 | 36/36 |
| `h1_macro` | `repetition` | `none` | 9 | 9/9 | 9/9 | 0/9 |
| `h1_physical` | `env_change` | `data_scale` | 36 | 36/36 | 36/36 | 0/36 |
| `h1_physical` | `intervention` | `aggregation_location` | 12 | 0/12 | 0/12 | 12/12 |
| `h1_physical` | `intervention` | `gac_work_mem` | 12 | 0/12 | 12/12 | 12/12 |
| `h1_physical` | `repetition` | `none` | 36 | 36/36 | 36/36 | 36/36 |
| `h3_panel` | `env_change` | `data_scale` | 6 | 6/6 | 5/6 | 0/6 |
| `h3_panel` | `env_change` | `wan_delay_ms` | 6 | 6/6 | 4/6 | 6/6 |
| `h3_panel` | `locality_shift` | `regional_eu_share` | 6 | 6/6 | 4/6 | 6/6 |
| `h3_panel` | `repetition` | `none` | 21 | 21/21 | 16/21 | 21/21 |
| `logistika` | `env_change` | `data_scale` | 18 | 17/18 | 17/18 | 0/18 |
| `logistika` | `intervention` | `aggregation_location` | 12 | 0/12 | 0/12 | 12/12 |
| `logistika` | `repetition` | `none` | 18 | 18/18 | 18/18 | 18/18 |
| `mixture` | `env_change` | `data_scale` | 192 | 174/192 | 174/192 | 0/192 |
| `mixture` | `intervention` | `regional_work_mem` | 80 | 8/80 | 8/80 | 0/80 |
| `mixture` | `intervention` | `worker_work_mem` | 80 | 46/80 | 46/80 | 0/80 |
| `mixture` | `locality_shift` | `worker_skew` | 80 | 0/80 | 0/80 | 0/80 |
| `regime_sig_blind` | `env_change` | `data_scale` | 72 | 16/72 | 24/72 | 0/72 |
| `regime_sig_blind` | `env_change` | `wan_delay_ms` | 28 | 28/28 | 28/28 | 0/28 |
| `regime_sig_blind` | `intervention` | `work_mem` | 24 | 6/24 | 6/24 | 0/24 |
| `regime_sig_blind` | `repetition` | `none` | 48 | 48/48 | 48/48 | 0/48 |
| `topology` | `env_change` | `topology_regions_3_to_4` | 30 | 13/30 | 7/30 | 0/30 |
| `topology` | `env_change` | `topology_workers_2_to_6` | 29 | 25/29 | 20/29 | 29/29 |
| `topology` | `repetition` | `none` | 88 | 86/88 | 83/88 | 88/88 |

### 3.1. Revizija memorijskih koraka (`work_mem`) za operativni test krive odziva

- **Jedinstvene vrijednosti `gac_work_mem_kb` (svih 1962 snimaka):** `4096` KiB (986), `32768` KiB (240), `16384` KiB (226), `64` KiB (156), `256` KiB (120), `262144` KiB (108), `65536` KiB (72)
- **Jedinstvene vrijednosti `regional_work_mem_kb`:** `64` KiB (1440), `262144` KiB (204), `4096` KiB (98), `64;4096` KiB (72), `32768` KiB (40), `16384` KiB (34), `1024;4096` KiB (16)
- **Jedinstvene vrijednosti `worker_work_mem_kb`:** `64` KiB (1450), `16384` KiB (154), `4096` KiB (98), `262144` KiB (84), `64;4096` KiB (72), `64;32768` KiB (20), `1024;4096` KiB (16), `32768` KiB (10)
- **Opaženi `work_mem` prelazi u parovima:**
  - `mixture` / `regional_work_mem`: `gac:32768->32768|reg:262144->64|wrk:16384->16384` (40 parova)
  - `mixture` / `worker_work_mem`: `gac:32768->32768|reg:262144->262144|wrk:16384->64` (40 parova)
  - `mixture` / `worker_work_mem`: `gac:32768->32768|reg:64->64|wrk:16384->64` (40 parova)
  - `mixture` / `regional_work_mem`: `gac:32768->32768|reg:262144->64|wrk:64->64` (40 parova)
  - `regime_sig_blind` / `work_mem`: `gac:16384->16384|reg:4096->64|wrk:4096->64` (24 parova)
  - `corpus` / `increase_regional_work_mem`: `gac:4096->4096|reg:64->262144|wrk:64->262144` (17 parova)
  - `corpus` / `increase_gac_work_mem`: `gac:64->262144|reg:64->64|wrk:64->64` (14 parova)
  - `h1_physical` / `gac_work_mem`: `gac:65536->64|reg:64->64|wrk:64->64` (12 parova)
  - `diff_loc` / `worker_work_mem`: `gac:4096->4096|reg:32768->32768|wrk:32768->64;32768` (4 parova)
  - `corpus` / `increase_regional_work_mem`: `gac:4096->4096|reg:4096->262144|wrk:4096->262144` (3 parova)
  - `diff_loc` / `worker_work_mem_swap`: `gac:4096->4096|reg:32768->32768|wrk:64;32768->64;32768` (2 parova)
  - `diff_loc` / `worker_work_mem`: `gac:4096->4096|reg:32768->32768|wrk:32768->64` (2 parova)
  - `corpus` / `increase_regional_work_mem`: `gac:4096->4096|reg:64->4096|wrk:64->4096` (1 parova)

## 4. Izvodljivost grupisanog razdvajanja bez curenja informacija (Dev / Test / Vanjski skup)

Da bi H1, H2 i H3 bili potpuno slobodni od curenja (isti SQL predložak, isto stanje ili ponavljanje nikada ne smiju biti i u treningu i u testu), dostupni skupovi prirodno se grupišu po **`(schema_name, logical_question_id)`** i kampanji:

1. **Razvojni skup `D1` (grupirana CV po SQL pitanju na `events` shemi, `r3w2`):**
   - `corpus` sadrži 14 logičkih SQL pitanja (500 stanja, 1.000 snimaka), ali su pitanja izrazito neujednačena (od 4 do 120 stanja po pitanju) i neka nemaju sve mehanizme.
   - `h1_physical` (4 nezavisna pitanja, 36 stanja, 108 snimaka) + `formula` (3 varijante, 36 stanja, 108 snimaka) daju čiste kontrolisane parove skale (`16x`), WAN-a (`0/40 ms`), `fetch_size` i mjesta agregacije.
   - **Upozorenje na preklapanje SQL pitanja:** `regime_sig_blind` dijeli 4 imena pitanja s `corpus`-om (`joined_event_sample`, `user_value_topk`, itd.), pa **nije** nezavisna SQL familija u odnosu na `corpus` — jeste test nove kombinacije parametara/nivoa, ali ne novog SQL-a!
2. **Kontrolisani H3 testovi na `events` shemi (potpuno zamrznut model):**
   - **WAN + skala + EU/US lokalnost:** `h3_panel` (3 izolovane familije `regional_aggregate`, `gac_fanin`, `repartition_join`, 21 stanje, 105 snimaka, 5 ponavljanja) — zasebne SQL definicije od `corpus`-a!
   - **Topološka generalizacija (`2 -> 6` workera i `3 -> 4` regiona):** `topology` (`r3w2s32`, `r3w6s32`, `r4w2s32`, 167 kompletnih tragova, 30 izvršenja × 2 ponavljanja po ćeliji) — omogućava neposredan test topološke invarijantnosti za `ISF_W`, `U_T`, `DRF`, `Tw_over_W`, `Tc_over_Ic`!
   - **Lokalizacija worker spilla (`W1 <-> W2`) i jednoregionalne mješavine:** `diff_loc` (40 tragova, 2 familije, `S0/S1/S2/S12`) i `mixture` (240 tragova, 8 familija) izvršeni su kroz GAC/FDW nad jednim regionom (`r1w2_single_region`), pa su `B` i `B_over_C` dostupni 100%, uz napomenu da ne sadrže međuregionalnu EU/US/APAC asimetriju.
3. **Vanjski domenski test (`D3` — `logistika` shema):**
   - Trenutno postoji 54 traga (18 pilot @ 4k + 36 main @ 125k, 12 poslovnih pitanja, 0 preklapanja sa `events` shemom).
   - **Kritična praznina:** u postojećoj logističkoj kampanji pri `work_mem = 64MB` i kolociranim tabelama ima **0 repartition slučajeva, 0 worker spilla, 0 regionalnog spilla, 0 GAC spilla, 0 WAN kašnjenja i 0 visokog worker skewa (`ISF_W >= 0,35`)**!

## 5. Šta se MOŽE uraditi offline, a koje tačno nove live ćelije nedostaju

### 5.1. Šta već možemo rigorozno provesti offline nad postojećim podacima (nulti cloud trošak)
- **H1a (normalizacija na istim putanjama: `B0`–`B4`):** kompletno mjerljivo na `corpus` + `h1_physical` + `formula` + `h3_panel` + `topology` (ukupno >1.500 globalnih tragova / >3.500 regionalnih putanja) za skalu (`16x`), WAN (`0–60 ms`), `fetch_size`, mjesto agregacije, kolokaciju vs repartition, i topološki prelaz `2 -> 6` workera i `3 -> 4` regiona.
- **H1b (izvršni opseg: globalni sažetak naspram regionalne putanje):** kompletno mjerljivo na istim globalnim tragovima, uključujući `h3_panel` EU/US pomak (50/50 -> 90/10) i `corpus` rebalans shardova.
- **H2 (čista `2 × 2` ablacija `KM-hard`, `KM-soft`, `FCM-hard`, `FCM-soft` kroz `K ∈ {2, 4, 6, 8, 12, 16}`):** kompletno izvodivo na istom H1 vektoru uz istu FCM funkciju pripadnosti, uz direktno mjerenje udaljenosti centara (provjera hipoteze o *center shrinkage* efektu) i stabilnosti po SQL familijama.
- **H3 (djelimično offline):** zamrznuti prenos na `h3_panel` (WAN + skala + EU/US lokalnost), `topology` (`2 -> 6` workera i `3 -> 4` regiona), `regime_sig_blind` (48 slijepih stanja) i `logistika` (samo za mjesto agregacije i skalu `4k -> 125k`).

### 5.2. Koje tačno nove live eksperimentalne ćelije stvarno nedostaju
1. **Proširena vanjska logistička kampanja (`D3`, NAJVEĆI PRIORITET):** dodati ciljane scenarije na `logistika` shemi koji stvarno aktiviraju **worker spill** (nizak `work_mem`), **regionalni spill**, **repartition spajanje** (nekolocirani join), **visoki worker skew** (`ISF_W >= 0,35`), **EU/US asimetriju** i **WAN kašnjenje** (npr. 0 i 40 ms) kroz 3–4 nezavisne logističke SQL familije (~72–144 izvršenja). Bez ovoga H3 vanjski test na logističkoj shemi ne može pošteno provjeriti koegzistenciju mehanizama ni prenos H2 modela.
2. **Djelimična memorijska kriva odziva (operativna validacija preko Citracer diffa, §5):** revizija `work_mem` koraka iznad jasno pokazuje da u postojećoj arhivi dominiraju **veliki binarni skokovi** (`64 KiB` <-> `4 MiB / 16 MiB / 64 MiB / 256 MiB`) — nema sistematskog višestepenskog niza (`64 KiB -> 256 KiB -> 1 MiB -> 4 MiB -> 16 MiB`) nad istim upitima. Za netrivijalan operativni test sličnosti odziva zaista je potreban mali ciljani live panel (~4 familije × 2 obima × 5 budžeta × 3 ponavljanja = 120 izvršenja).
3. **Popuna praznih ćelija `2 × 2 × 2` matrice na `events` shemi:** provjeriti u Tabeli 2.2 gore koje od 8 kombinacija `(repartition × agregacija × worker_spill)` imaju malo nezavisnih SQL familija (npr. repartition + GAC-only agregacija + worker spill), i po potrebi dodati samo te prazne ćelije umjesto ponavljanja već bogato pokrivenih kombinacija.
