# Offline evaluacijski izvještaj (Faze 1–4, revidirano za `v1.0-frozen` + `v1.1-zscore`)

Ovaj izvještaj dokumentuje kompletne, reproduktivne i nepristrasne rezultate **Faza 1–4** izvršenih nad offline arhivom, s ugrađenim revizijskim korekcijama prije prospektivne live faze **`L1–L3`** (324 mjerenja):
- Originalni protokol **`v1.0-frozen`** (`PROTOCOL_SHA256SUMS`, 4/4 `OK`) i zamrznuti model **`model_freeze.json`** (`MODEL_FREEZE.sha256`, `794a11469aaf484b...`, skaler `median_iqr`) ostaju **potpuno neizmijenjeni**.
- Zasebno je zamrznut verzionisani komparator **`v1.1-zscore`** ([protocol_v1_1_addendum.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/protokol/protocol_v1_1_addendum.md), `PROTOCOL_V1_1_SHA256SUMS`, `model_freeze_v1_1_zscore.json`, `MODEL_FREEZE_V1_1.sha256`, `4863ffc6412ee880...`), treniran isključivo nad `D1_dev`, s eksplicitnom napomenom da je njegovo unapređenje iz predregistrovane osjetljivosti u drugu zaključanu varijantu motivisano offline nalazima prije prikupljanja prospektivnih `L1–L3` podataka.
- Svi H3 statusi prolaznosti (`PASS / PARTIAL / FAIL`) i dvojne donje granice kataloga ($E_{\min}^{\mathrm{hard}}$ i $E_{\min}^{\mathrm{conv}}$) **100% su mašinski generisani** skriptom [audit_and_freeze_v1_1.py](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/cjevovod/audit_and_freeze_v1_1.py) i pohranjeni u [h3_verdict_audit_tables.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/cjevovod/rezultati_offline/h3_verdict_audit_tables.md) i [h3_verdict_audit_v1_0_and_v1_1.json](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/cjevovod/rezultati_offline/h3_verdict_audit_v1_0_and_v1_1.json).

---

## 1. Faza 1 — Zamrzavanje protokola i pre-flight regresijska kapija

- **Inventar (`build_inventory.py`):** 1.962 jedinstvena izvršenja (0 grešaka parsiranja), 3.947 regionalnih putanja (`420` s >1 FDW granom prema istom regionu), 54 nezavisne semantičke SQL familije (`42` `events` + `12` `logistika`).
- **Pre-flight regresijska kapija (`verify_inventory_regression.py` $\to$ `regression_audit.json`) — 8/8 PROŠLO:**
  1. `T_c_bytes == T_c_outer_bytes + T_c_internal_bytes`: **3.947/3.947** (0 odstupanja).
  2. Jedinstvenost internih faza (`citus_internal_stage_plan`): **557/557** putanja (`stage_observation_count > 1 == 0`, 0 duplikata `canonical_stage_id`, 557/557 `REG Shared Hit < max(INT Shared Hit)`).
  3. Particija međufazne razmjene: `intermediate_exchange = 293` = `repartition (241)` + `broadcast (52)` + `unknown (0)`, 0 nekonzistentnosti.
  4. Algebarski identitet `ISF_W == W_spread_abs / W_isf_denom_abs`: **3.923/3.923**, `max |err| = 4,99e-7` (granica 6-decimalnog CSV zapisa `5e-7`).
  5. Sigurni vršni spill `Tw_max_over_W`: **0 padova** na svim `W > 0` putanjama (uklj. `1.816` repartition worker zadataka s `W_i = 0`).
  6. Zajednička potpunost `P_core 8D` i `9D`: **3.923/3.947 (99,39%)** `observed`, `8` `undefined_zero_denominator`, `16` `missing`, 0 preklapanja 4-stupanjskih statusa.
  7. Izolacija semantičkih SQL familija: `D1_dev = 20`, `D2_retro_param` preklapanje `4` (očekivano — novi parametri istih predložaka), `D2_retro_panel = 0`, `D2_retro_topo = 0`, `D2_retro_log = 0` curenja.

---

## 2. Faza 2a — Offline H1: Normalizacija (`H1a`) i izvršni opseg (`H1b`) na `D1_dev`

### 2.1. Provjera zajedničkog presjeka uzoraka i efektivne veličine uzorka

- Razvojni skup `D1_dev` obuhvata `1.184` `state-path` zapisa iz `20` semantičkih SQL familija (`corpus` 14, `h1_physical` 4, `formula` 2).
- Relativne reprezentacije dostupne su na **`1.180` zajedničkih `state-path` zapisa** (4 putanje otpadaju zbog nedefinisanog nazivnika), ali **revizija zajedničkog presjeka potvrđuje da su skupovi `P2` (`3.030`), `P3` (`2.759`) i `P4` (`959`) parova 100% identični** između `1.184` i `1.180` (4 ispuštene putanje uticale su samo na 4 `P1` i 2 `P2_other` para). Ponovno skaliranje `B0/B1/B2` strogo nad presjekom `1.180` mijenja uparene razlike za najviše `0,0008`.
- **Važna metodološka ograda o veličini uzorka:** iako `D1_dev` ima `20` SQL familija i hiljade generisanih parova, **tačno `8` nezavisnih semantičkih SQL familija** sadrži istovremeno i `P2` i `P3` parove za primarni H1 kriterij (`events:corpus:dba_local_memory_topk`, `event_raw_wide_sample`, `top_tenants`; `events:formula:agg_raw_or_regional`; `events:h1_physical:active_users`, `category_tenant`, `tenant_day`, `user_totals`). Svi 95% bootstrap intervali računaju se nad tih **`nf = 8` nezavisnih familija**, a ne nad brojem parova.

### 2.2. Glavni rezultati na strogom zajedničkom presjeku (`n = 1.180`, `nf = 8`)

| Reprezentacija | `median_iqr` `P2 vs P3` AUROC [95% CI] | `Sep(P3/P2)` | `P2:scale` | `P2:WAN` | `zscore` `P2 vs P3` AUROC [95% CI] | `zscore Sep` | `zscore P2:scale` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `B0_time_fdw` (vremena + FDW) | `0,7657 [0,6589, 0,8692]` | 1,92× | 1,289 | 0,558 | `0,7537 [0,6497, 0,8555]` | 1,89× | 1,480 |
| `B1_match_8D` (sirovi apsolutni) | `0,2925 [0,1922, 0,4033]` | 0,62× | 7,255 | 0,000 | `0,3333 [0,2496, 0,4242]` | 0,99× | 3,709 |
| `B2_match_8D` (`log1p` apsolutni) | `0,9664 [0,9164, 0,9966]` | 4,22× | 1,200 | 0,000 | `0,9602 [0,9212, 0,9909]` | 3,45× | 1,378 |
| **`B3_match_8D` (`P_core 8D`)** | **`0,9509 [0,8847, 0,9926]`** | **12,89×** | **0,532** | **0,000** | **`0,9766 [0,9502, 0,9962]`** | **27,43×** | **0,192** |
| `B4_match_8D` (`B2 + B3` spojeno) | `0,9587 [0,9026, 0,9951]` | 4,44× | 2,216 | 0,000 | `0,9682 [0,9356, 0,9952]` | 4,31× | 1,416 |
| `B3_match_9D` (`P_core 8D + B/W`) | `0,9535 [0,8935, 0,9923]` | 13,34× | 0,542 | 0,000 | `0,9776 [0,9502, 0,9962]` | 27,91× | 0,211 |
| `P_ext_A_single_stage` (`cov=1106`) | `0,9735 [0,9377, 0,9972]` | 15,83× | 0,617 | 0,000 | — | — | — |
| `P_ext_B_drained` (`cov=667`, `nf=5`) | `1,0000 [1,0000, 1,0000]` | 75,74× | 0,223 | 0,000 | — | — | — |

**Uparene razlike na zajedničkom presjeku (`n = 1.180`, `nf = 8`):**

| Poređenje | `median_iqr` Δ [95% CI] | W/T/L | `zscore` Δ [95% CI] | W/T/L | Ishod |
|---|---|---:|---|---:|---|
| `B3_match_8D − B1_match_8D` | **`+0,6584 [+0,5246, +0,7861]`** | 8/0/0 | **`+0,6433 [+0,5542, +0,7282]`** | 8/0/0 | Jasna prednost |
| `B3_match_8D − B0_time_fdw` | **`+0,1852 [+0,0531, +0,3147]`** | 7/0/1 | **`+0,2229 [+0,1211, +0,3250]`** | 8/0/0 | Jasna prednost |
| `B3_match_8D − B2_match_8D` | `-0,0155 [-0,1042, +0,0675]` | 1/4/3 | `+0,0164 [-0,0041, +0,0421]` | 3/4/1 | **Prednost nije statistički ustanovljena (CI obuhvata 0)** |
| `B3_match_8D − B4_match_8D` | `-0,0078 [-0,0179, -0,0004]` | 0/5/3 | `+0,0084 [-0,0079, +0,0333]` | 2/4/2 | Zavisi od skalera |
| `B3_match_9D − B3_match_8D` | `+0,0026 [-0,0011, +0,0091]` | 1/5/2 | `+0,0010 [-0,0042, +0,0078]` | 1/5/2 | Zanemariv dobitak (`P_core_8D` izabran 20/20 foldova) |

**Kalibrisani zaključak za H1:**
- **Relativni pokazatelji potvrđeno nadmašuju sirove apsolutne i vremenske metrike, a u odnosu na logaritamske apsolutne metrike pružaju izraženiju skalnu stabilnost (`7,2×` manji medijanski pomak pri skaliranju pod `zscore`: `0,192` vs `1,378`, uz `Sep = 27,43×` vs `3,45×`), uz uporedivu sposobnost razlikovanja fizičkih režima (CI za $\Delta\mathrm{AUROC}$ obuhvata nulu pod oba skalera).**
- **Ključni metodološki nalaz o skaliranju:** izbor relativnih pokazatelja sam po sebi nije dovoljan — naknadno skaliranje dominira geometrijom prostora udaljenosti. Pod `median_iqr + std_fallback`, ograničene koordinate s malim IQR-om (`fdw_local_rej`: `IQR = 0,0323`; `ISF_W`: `IQR = 0,0386`) dobijaju **59× odnosno 44× veći kvadratni doprinos** (po pomaku od `1 SD`) u odnosu na koordinate s `IQR = 0` (`Tw/W`, `Tw_max/W`, `D_rep/W` preko `std_fallback`).
- **H1b (izvršni opseg):** na homogenim prelazima globalni `G_sum`/`G_mean` postižu uporediv `P2 vs P3` AUROC (`0,961/0,959`), ali na **19 heterogenih izvršenja u `D1_dev`** (`30` parova putanja različitog režima unutar istog izvršenja) i `30` višegranskih stanja, putanjski `P_core 8D` ih razdvaja **`6,8×` (`median_iqr`) / `26,0×` (`zscore`)**, dok su globalni sažeci identično slijepi (`0,000`).
- **Permutacijska invarijantnost i `diff_loc`:** deterministička zamjena oznaka workera daje `max_diff = 2,22e-16` (`ISF_W`) i `1,14e-13` (`Tw_max_over_W`); `diff_loc` `S1` i `S2` su fizički asimetrični (`565 KiB` vs `98 KiB`, `221 KiB` vs `115 KiB`).

---

## 3. Faza 2b — Offline H2 (`2 × 2` ablacija) i H3b retrospektivni LOCO

### 3.1. Primarni kriterij H2 ($\Delta_{\mathrm{H2}}$ na mješovitim režimima, $K \in \{2, 4, 6\}$)

| Varijanta H2 | Primarni $\Delta_{\mathrm{H2}}$ (`FCM-soft − KM-hard`) [95% CI] | Meko dekod. (`KMs − KMh`) | FCM centri (`FCMs − KMs`) | Sve putanje Δ | Kontin. profil ΔMAE |
|---|---:|---:|---:|---:|---:|
| **Primarni (`v1.0`): `P_core_8D`, `median_iqr`, `m=2,0`** | **`-0,0093 [-0,0280, +0,0074]`** *(neodlučiv)* | `-0,0032` | `-0,0061` | `-0,0047` | **`+0,2044 [+0,0632, +0,3884]`** |
| Osjetljivost (`v1.1`): `P_core_8D`, `zscore`, `m=2,0` | **`+0,0141 [-0,0111, +0,0356]`** *(neodlučiv)* | `+0,0100` | `+0,0041` | `+0,0120` | `+0,1214` |
| Sekundarna ablacija: `P_core_7D` (`median_iqr`) | `-0,0332 [-0,0490, -0,0178]` *(sig.)* | `-0,0051` | `-0,0281` | `-0,0151` | `+0,2078` |
| Sekundarna ablacija: `P_core_9D` (`median_iqr`) | `-0,0121 [-0,0290, +0,0023]` *(neodlučiv)* | `0,0000` | `-0,0121` | `-0,0077` | `+0,2002` |
| Osjetljivost: `m = 1,5` (`median_iqr`) | `-0,0155 [-0,0304, -0,0029]` *(sig.)* | `-0,0078` | `-0,0077` | `-0,0080` | `+0,0432` |
| Osjetljivost: `m = 2,5` (`median_iqr`) | `+0,0056 [-0,0161, +0,0255]` *(neodlučiv)* | `+0,0059` | `-0,0004` | `+0,0051` | `+0,4586` |
| Osjetljivost: `corpus`-only (`14` familija) | `-0,0180 [-0,0258, -0,0097]` *(sig.)* | `+0,0028` | `-0,0208` | `-0,0071` | `+0,3927` |

**Revizija `P_core_7D` ablacije po pojedinačnim metama (prosjek preko $K \in \{2,4,6\}$, `FCM-soft − KM-hard`):**
Poboljšanje u sekundarnoj `7D` ablaciji **nije** proizašlo iz boljeg prepoznavanja repartitiona (`repartition_present: -0,0022`), već prvenstveno iz **worker spilla (`-0,0271`)**, **regionalnog spilla (`-0,0193`)** i **regionalne agregacije (`-0,0116`)** (jer je uklanjanje `D_rep/W` promijenilo raspodjelu centara u `median_iqr` prostoru).

**Nijansirani zaključak za H2:**
- **Poznate kombinacije:** FCM nema potvrđenu opštu prednost nad K-meansom. Pri `K=16` (`median_iqr`), `KM-hard` (`0,1174` Brier, `0,5359` MAE) nadmašuje i `FCM-soft` na `K=16` (`0,1670`) i kompaktni `FCM-soft` na `K=6` (`0,2156`). Pod `zscore`, `KM-hard` već pri `K=6` postiže `0,0345` ALL Brier (`0,0964` MIXED, `84,1%` tačnih 4-bitnih potpisa).
- **Numerička vjernost profila (MAE):** tvrdi modeli su dosljedno uspješniji.
- **Očuvanje E1 sličnosti u zajedničkom dekodiranom prostoru:** meko dekodiranje ostvaruje izrazit dobitak (`K=4`, `median_iqr`: `KM-hard = 0,683`, `FCM-hard = 0,731` $\to$ `KM-soft = 0,902`, `FCM-soft = 0,912`; `K=6`, `zscore`: `0,922 -> 0,970 / 0,960`), pri čemu **`KM-soft` nosi gotovo čitav dobitak bez potrebe za FCM centrima**.

### 3.2. H3b retrospektivni LOCO (*unseen-family*) pri fiksnim `K = 6` i `K = 12` s dvojnom granicom kataloga

Puna tabela za oba skalera nalazi se u [h3_verdict_audit_tables.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/cjevovod/rezultati_offline/h3_verdict_audit_tables.md). Ključni nalaz dvojne granice ($E_{\min}^{\mathrm{hard}}$ = najbolji pojedinačni prototip u zamrznutom katalogu; $E_{\min}^{\mathrm{conv}}$ = najbolja konveksna kombinacija u tom istom katalogu):
- Na **3 od 4 izostavljene ćelije** meko dekodiranje (`KM-soft` i `FCM-soft`) konzistentno nadmašuje tvrde metode — i pod **`v1.1-zscore` stvarno probija teorijsku donju granicu najboljeg pojedinačnog prototipa ($E_{\min}^{\mathrm{hard}}$)**:
  - `(0,0,1,1)` (`K=6`, `zscore`): $E_{\min}^{\mathrm{hard}} = 0,2495$, `KM-hard = 0,2563` $\to$ **`KM-soft = 0,1552`**, **`FCM-soft = 0,1736`** ($E_{\min}^{\mathrm{conv}} = 0,0845$);
  - `(1,0,0,1)` (`K=6`, `zscore`): $E_{\min}^{\mathrm{hard}} = 0,2145$, `KM-hard = 0,2285` $\to$ **`KM-soft = 0,1882`**, **`FCM-soft = 0,1925`** ($E_{\min}^{\mathrm{conv}} = 0,1132$);
  - `(1,0,1,1)` (`K=12`, `zscore`): $E_{\min}^{\mathrm{hard}} = 0,2500$, `KM-hard = 0,2500` $\to$ **`KM-soft = 0,2205`** ($E_{\min}^{\mathrm{conv}} = 0,1238$).
- Ćelija `(1,0,1,0)` ostaje iskren kontraprimjer pri `K=6` (`KM-hard = 0,2550/0,2654` vs `KM-soft = 0,2652/0,2845`), a glavni izvor prednosti na neviđenim kombinacijama ponovo je **meko dekodiranje (`KM-soft`), ne nužno FCM učenje centara**.

---

## 4. Faze 3–4 — Zamrznuti modeli (`v1.0-frozen` i `v1.1-zscore`) i mašinski verifikovana H3 evaluacija

### 4.1. Empirijska topološka stabilnost (`D2_retro_topo`, nulto refitovanje)

| Verzija modela | Topološki prelaz | Uparenih istog režima (`diff`) | Medijan `z`-pomaka (`same` / `diff`) | Zamrznuto `K=6` slaganje (`KM` / `FCM`) | Medijan FCM TVD |
|---|---|---:|---:|---:|---:|
| **`v1.0-frozen`** (`median_iqr`) | `workers 2 -> 6` | 68 (`0`) | `0,229` / — | **`100,0%` / `100,0%`** | `0,0027` |
| **`v1.0-frozen`** (`median_iqr`) | `regions 3 -> 4` (zajedn.) | 69 (`4`) | `0,705` / `2,604` (`3,7×`) | **`100,0%` / `100,0%`** | `0,0183` |
| **`v1.1-zscore`** (`zscore`) | `workers 2 -> 6` | 68 (`0`) | **`0,034`** / — | **`100,0%` / `100,0%`** | **`0,0005`** |
| **`v1.1-zscore`** (`zscore`) | `regions 3 -> 4` (zajedn.) | 69 (`4`) | **`0,116` / `1,444` (`12,4×`)** | **`100,0%` / `100,0%`** | **`0,0025`** |

**Kalibrisana ograda:** ova mjerenja pružaju snažan dokaz **stabilnosti** uparenih regionalnih putanja očuvanog režima pri topološkim promjenama, ali **ne** dokazuju univerzalnu topološku invarijantnost ni identičnost cijelog globalnog izvršenja, jer u prelazu `2 -> 6` workera ima `0`, a u `3 -> 4` regiona samo `4` uparena slučaja promijenjenog režima (dokaz diskriminativnosti kroz topološke promjene slabiji je od dokaza stabilnosti).

### 4.2. Sažetak mašinskih H3 statusa (`PASS / PARTIAL / FAIL` pri fiksnim `K = 6` i `K = 12`)

Kompletna mašinski generisana tabela sa `fam_trPrev`, pragom Pravila A (`0,60 × fam_trPrev`), pragom Pravila B (`dev_OOF + 0,080`) i `ALL` vs `KNOWN_COMBOS` podskupovima nalazi se u [h3_verdict_audit_tables.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/cjevovod/rezultati_offline/h3_verdict_audit_tables.md). Ključni ispravci i razlike između `v1.0-frozen` i `v1.1-zscore`:

1. **Topologija (`r3w2`, `r3w6`, `r4w2`):**
   - Pod **`v1.0-frozen`** pri `K=6`: na `r3w6` i `r4w2` tvrdi modeli (`KM-hard`, `FCM-hard`) dobijaju **`PARTIAL (✗/✓)`** (prolaze Pravilo B, ali promašuju apsolutni prag `0,60 × fam_trPrev` za `~0,004–0,006`), dok **`KM-soft` (`0,0874 / 0,1064`) i `FCM-soft` (`0,0884 / 0,1071`) dobijaju `PASS (✓/✓)`**; pri `K=12` `KM-hard`, `KM-soft` i `FCM-soft` svi prolaze (`PASS`).
   - Pod **`v1.1-zscore`** pri `K=6`: **sva 4 topološka skupa (`r3w2`, `r3w6`, `r4w2`, `all`) prolaze oba kriterija (`PASS ✓/✓`) za sve 4 metode** (`r3w6`: `KM-hard = 0,0572`, `FCM-hard = 0,0469`, `KM-soft = 0,0667`, `FCM-soft = 0,0700`).
2. **`h3_panel` (WAN + skala + 90/10 EU/US):**
   - Na podskupu **`KNOWN_COMBOS`** (`regional_aggregate`, `gac_fanin`, `28` putanja) **oba modela (`v1.0` i `v1.1`) i sve 4 metode dobijaju `PASS (✓/✓)`** na oba fiksna $K$ (`v1.1 K=6`: `KM-hard = 0,0105`, `FCM-soft = 0,0221`; `v1.0 K=6`: `0,0175` / `0,0325`).
   - Na `ALL` putanjama oba modela su **`PARTIAL (✓/✗)`** zbog `14` putanja neviđene kombinacije `(1,1,1,0)` (`repartition_join`). Dvojne granice konkretnog zamrznutog kataloga na `K=6` iznose: `v1.0`: $E_{\min}^{\mathrm{hard}} = 0,4474$, $E_{\min}^{\mathrm{conv}} = 0,3990\ (\mathrm{KM}) / 0,3745\ (\mathrm{FCM})$ naspram stvarnih `0,4474 / 0,4547` (`82,4%` greške čini nereduktibilno ograničenje zamrznutog kataloga i konveksnog dekodera, a `17,6%` dodatna greška dodjele pripadnosti); pod `v1.1 K=12`, $E_{\min}^{\mathrm{hard}} = 0,2623$, $E_{\min}^{\mathrm{conv}} = 0,1941$, a `KM-hard`/`FCM-hard` dostižu samu granicu tvrdog kataloga (`0,2623`).
3. **`logistika` (starih 54 traga), `regime_sig_blind`, `mixture`, `diff_loc`:**
   - Pod `v1.0-frozen` pri `K=6`: sva četiri skupa su `FAIL` ili `PARTIAL` (na `logistika` i `regime_sig_blind` `88%–90%` zbira grešaka potiče od `regional_spill_present`: `0,563` i `0,592` zbog `81,6%` `reg_spill=1` pristrasnosti `D1_dev` i potrošnje `3/6` centara na `ISF_W`/`fdw_local_rej`).
   - Pod `v1.1-zscore` pri `K=12` na `logistika`: `KM-soft` (`0,1214`) i `FCM-soft` (`0,1134`) dostižu `PASS (✓/✓)`, dok tvrdi modeli ostaju `FAIL` (`0,1649 / 0,1620`).
   - **Ključna ograda za staru `logistika` kampanju:** gotovo nulte greške za `repartition` (`0,0001`) i `worker_spill` (`0,0117`) na postojećim tragovima dokazuju isključivo prepoznavanje njihovog **odsustva** (u staroj logističkoj kampanji nema nijednog pozitivnog slučaja repartitiona ni spilla). Upravo zato je prospektivni live panel **`L2`** (s pravim pozitivnim slučajevima repartitiona, worker spilla, regionalnog spilla, skewa i WAN-a) nužan za poštenu vanjsku validaciju.

---

## 5. Spremnost za Fazu 5 (prospektivnih 324 live mjerenja `L1–L3`)

- Oba zamrznuta modela (**`v1.0-frozen`** i **`v1.1-zscore`**) zaključana su SHA-256 sumama isključivo nad `D1_dev` prije prikupljanja ijednog novog live traga.
- Na novim `L1–L3` tragovima oba modela će se evaluirati paralelno bez ponovnog treniranja (nulti dodatni cloud trošak), uz fiksne tačke `K = 6` i `K = 12` i iste mašinske kriterije iz [protocol_v1_1_addendum.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/protokol/protocol_v1_1_addendum.md).
