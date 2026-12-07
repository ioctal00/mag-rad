# Prospektivna live evaluacija i završna offline revizija (Faza 5: L1–L3, 324 mjerena izvršenja)

> **Eksperimentalna faza je zatvorena. Svi rezultati ispod su 100% prospektivni (nulto ponovno treniranje / refitovanje, bez `v1.2`, bez balansiranja na `L1–L3`).**
> Oba zamrznuta modela — **`v1.0-frozen`** (`median_iqr`, `model_freeze.json`) i **`v1.1-zscore`** (`zscore`, `model_freeze_v1_1_zscore.json`) — evaluirani su paralelno nad potpuno istim novim tragovima (`324` izvršenja = `972` regionalne putanje, `108` stanja = `324` kanonskih `state-path` zapisa), uz unaprijed fiksirane tačke **`K = 6`** i **`K = 12`**. Svaki broj ispod verifikovan je prema `live_prospective_results.json` i `final_offline_audit.json` (`0` internih neslaganja u JSON-u).

## 1. Sažetak kvaliteta snimanja i ostvarenih fizičkih režima

- **Ukupno mjerenih izvršenja:** `324` / `324` (`100%` SHA-256 verifikovano, `0` grešaka parsiranja).
- **Ukupno regionalnih putanja:** `972` (`324` kanonskih `state-path` zapisa).
- **Potpunost `P_core 8D` (`observed`):** `324` / `324`.
- **Ostvareni `L2` mehanizmi (ranije `0` u staroj logističkoj kampanji):** `repartition = 30`, `worker_spill = 33`, `regional_spill = 18`, `high_skew (ISF_W >= 0,35) = 12`, `window_only = 9`.

## 2. Prospektivni H1 na vanjskoj shemi `logistika` (`L2`, zamrznuti `D1_dev` skaleri)

> **Važna metodološka oznaka:** glavni `L2` rezultat (`P2 = 18` vs `P3 = 69`) predstavlja **objedinjenu (*pooled*) metriku** nad parovima, dok je offline H1 na `D1_dev` **familija-ponderisana** metrika (`nf = 8` familija). Budući da `P2` parovi u `L2d` postoje samo za `2` SQL familije (`LQ1`: 6 `scale_4x` + 6 `wan_40ms`; `LQ5`: 3 `scale_4x` + 3 `wan_40ms`), a `P3` obuhvata `5` familija (`LQ1`, `LQ2`, `LQ3_raw_sort`, `LQ5`, `LQ6`), ispod su prikazane i **zajedničke SQL familije (`LQ1`, `LQ5`, `nf = 2`, `P3_common = 30`)** i **isključivo skalni `P2` parovi (`scale-only`, `n = 9`, bez `WAN 40 ms` parova koji za nevremenske pokazatelje trivijalno daju udaljenost `0,000`)**.

### 2.1. Pregled objedinjenih (*pooled*), zajedničkih familija i *scale-only* `P2` rezultata

| Skaler (`D1_dev`) | Reprezentacija | **Pooled** `P2(18) vs P3(69)` (`Sep`) | **Pooled scale-only** `P2_sc(9) vs P3(69)` (`Sep`) | **Zajed. fam. pooled** `P2(18) vs P3_com(30)` | **Zajed. fam. pooled scale-only** `P2_sc(9) vs P3_com(30)` (`Sep`) | **Zajed. fam. ponder.** `nf=2` (`all` / `scale-only`) | Po familiji (`scale-only`: `LQ1` / `LQ5`) |
|---|---|---:|---:|---:|---:|---:|---:|
| `median_iqr` | `B0_time_fdw` | `0.6345` (1.3×) | `0.6747` (1.9×) | `0.6481` | `0.6852` (1.9×) | `0.5787` / `0.6250` | `0.2500` / `1.0000` |
| `median_iqr` | `B1_match_8D` | `0.5217` (0.7×) | `0.0435` (0.2×) | `0.5000` | `0.0000` (0.2×) | `0.5000` / `0.0000` | `0.0000` / `0.0000` |
| `median_iqr` | `B2_match_8D` | `0.9565` (8.2×) | `0.9130` (3.3×) | `0.9000` | `0.8000` (3.3×) | `0.9167` / `0.8333` | `0.6667` / `1.0000` |
| `median_iqr` | `B3_match_8D` | `0.9855` (94.1×) | `0.9710` (2.5×) | `0.9667` | `0.9333` (2.6×) | `0.9792` / `0.9583` | `0.9167` / `1.0000` |
| `median_iqr` | `B4_match_8D` | `0.9855` (9.4×) | `0.9710` (2.9×) | `0.9667` | `0.9333` (3.0×) | `0.9792` / `0.9583` | `0.9167` / `1.0000` |
| `zscore` | `B0_time_fdw` | `0.6006` (1.2×) | `0.6570` (1.9×) | `0.6315` | `0.6889` (1.8×) | `0.5625` / `0.6250` | `0.2500` / `1.0000` |
| `zscore` | `B1_match_8D` | `0.5217` (0.6×) | `0.0435` (0.2×) | `0.5000` | `0.0000` (0.2×) | `0.5000` / `0.0000` | `0.0000` / `0.0000` |
| `zscore` | `B2_match_8D` | `0.9565` (7.3×) | `0.9130` (2.8×) | `0.9000` | `0.8000` (2.8×) | `0.9167` / `0.8333` | `0.6667` / `1.0000` |
| `zscore` | `B3_match_8D` | `0.9855` (214.7×) | `0.9710` (8.2×) | `0.9667` | `0.9333` (8.7×) | `0.9792` / `0.9583` | `0.9167` / `1.0000` |
| `zscore` | `B4_match_8D` | `0.9662` (9.2×) | `0.9324` (3.8×) | `0.9222` | `0.8444` (3.9×) | `0.9306` / `0.8611` | `0.7222` / `1.0000` |

- **Ključni uvid odvajanja `scale-only` `P2` parova:** uklanjanjem `9` `WAN 40 ms` parova (gdje `B1–B4` imaju trivijalnu `0,000` udaljenost), `Sep(P3/P2)` za `B3_match_8D` pod `zscore` spušta se sa vještački visokih `214,7×` na stvarnih **`8,2×`** (`pooled`) odnosno **`8,7×`** (`zajedničke familije`), ali i dalje jasno nadmašuje `B2_match_8D` (`2,8×`, AUROC `0,9710` vs `0,9130` pooled; `0,9583` vs `0,8333` familija-ponderisano na `nf = 2`), `B4_match_8D` (`3,8×`), `B0` (`1,9×`) i `B1` (`0,2×`, AUROC `0,0435`). Pod `median_iqr` `Sep(P3/P2)` na *scale-only* parovima pada na `2,5×` (ispod `B2` `3,3×`), što dodatno potvrđuje osjetljivost na izbor skalera.
- **Napomena o dodatnih `15` `L2b` `worker_spill` parova (`9` `LQ5` + `6` `LQ6`) van originalnog skupa `P3 = 69`:** njihovo uključivanje (ukupno `P3 = 84`) daje praktično identičan ishod na *scale-only* parovima pod `zscore`: `B3_match_8D` pooled `0.9762` (`Sep 8.2×`), `nf=2` familija-ponderisano `0.9583` naspram `B2_match_8D` `0.9286` (`0.8333`). Zbog samo `nf = 2` zajedničke familije na `L2` ne računaju se formalni familija-bootstrap CI na ovom panelu.

### 2.2. Medijani faktora udaljenosti na `L2` (`P2` i `P3` po mehanizmu)

| Skaler (`D1_dev`) | Reprezentacija | `P2:scale 4×` (9) | `P2:WAN 40ms` (9) | `P3:coloc↔rep` (24) | `P3:agg` (18) | `P3:wsp` (12) | `P3:rsp` (15) |
|---|---|---:|---:|---:|---:|---:|---:|
| `median_iqr` | `B0_time_fdw` | 0.399 | 1.008 | 3.205 | 0.947 | 0.106 | 0.082 |
| `median_iqr` | `B1_match_8D` | 0.788 | 0.000 | 0.138 | 0.558 | 0.112 | 0.133 |
| `median_iqr` | `B2_match_8D` | 1.053 | 0.000 | 3.430 | 1.349 | 3.480 | 3.534 |
| `median_iqr` | `B3_match_8D` | 1.495 | 0.000 | 3.697 | 3.645 | 3.593 | 4.383 |
| `median_iqr` | `B4_match_8D` | 1.717 | 0.000 | 5.040 | 3.890 | 4.967 | 5.735 |
| `zscore` | `B0_time_fdw` | 0.456 | 1.334 | 3.677 | 1.053 | 0.124 | 0.089 |
| `zscore` | `B1_match_8D` | 0.688 | 0.000 | 0.137 | 0.320 | 0.112 | 0.055 |
| `zscore` | `B2_match_8D` | 1.214 | 0.000 | 3.437 | 1.725 | 3.480 | 2.339 |
| `zscore` | `B3_match_8D` | 0.419 | 0.000 | 3.696 | 1.076 | 3.593 | 2.232 |
| `zscore` | `B4_match_8D` | 1.269 | 0.000 | 5.044 | 2.046 | 4.967 | 3.322 |

## 3. Prospektivni H3a mašinski statusi prolaznosti (`v1.0-frozen` vs `v1.1-zscore`, pragovi Pravila B po metodi)

> **Revizija Pravila B (`audit_rule_b_json`):** provjerom prema `live_prospective_results.json` potvrđeno je **`0` internih neslaganja** — JSON je od početka računao Pravilo B prema vlastitom `dev_OOF + 0,080` svake metode. Prethodni prikaz zajedničke kolone `dev_OOF` iz `KM-hard` uklonjen je i zamijenjen tačnim pragovima po metodi u zaglavlju svake kolone (isti ispravak primijenjen je i u `rezultati_offline/h3_verdict_audit_tables.md`, gdje je zajednička kolona skrivala 12 vizuelnih kontradikcija).

### v1.0-frozen (`median_iqr`)

#### Fiksni `K = 6`

> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`, fiksni `K = 6`):** `KM-hard`: `dev_OOF=0.0852` → `B≤0.1652`; `KM-soft`: `dev_OOF=0.0849` → `B≤0.1649`; `FCM-hard`: `dev_OOF=0.0783` → `B≤0.1583`; `FCM-soft`: `dev_OOF=0.0840` → `B≤0.1640`.

| Prospektivni panel (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`A≤0,60×`) | `KM-hard` (B≤`0.1652`) | `KM-soft` (B≤`0.1649`) | `FCM-hard` (B≤`0.1583`) | `FCM-soft` (B≤`0.1640`) |
|---|---|---:|---|---|---|---|
| `L1_H3b_L1a_L1b` (36/3/36) | `ALL` | 0.6446 (`0.3868`) | `0.3628` **PARTIAL** (✓/✗) | `0.3821` **PARTIAL** (✓/✗) | `0.3628` **PARTIAL** (✓/✗) | `0.3767` **PARTIAL** (✓/✗) |
| `L1_H3a_L1c_L1d` (24/4/20) | `ALL` | 0.3499 (`0.2100`) | `0.4409` **FAIL** (✗/✗) | `0.3598` **FAIL** (✗/✗) | `0.4412` **FAIL** (✗/✗) | `0.3585` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1817 (`0.1090`) | `0.2358` **FAIL** (✗/✗) | `0.2224` **FAIL** (✗/✗) | `0.2362` **FAIL** (✗/✗) | `0.2334` **FAIL** (✗/✗) |
| `L2_all` (144/8/36) | `ALL` | 0.2886 (`0.1732`) | `0.2980` **FAIL** (✗/✗) | `0.2622` **FAIL** (✗/✗) | `0.2844` **FAIL** (✗/✗) | `0.2610` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2370 (`0.1422`) | `0.2531` **FAIL** (✗/✗) | `0.2227` **FAIL** (✗/✗) | `0.2504` **FAIL** (✗/✗) | `0.2255` **FAIL** (✗/✗) |
| `L2a_spill_agg_win` (54/4/6) | `ALL` | 0.2048 (`0.1229`) | `0.2441` **FAIL** (✗/✗) | `0.2048` **FAIL** (✗/✗) | `0.2198` **FAIL** (✗/✗) | `0.2055` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1789 (`0.1073`) | `0.2056` **FAIL** (✗/✗) | `0.1827` **FAIL** (✗/✗) | `0.2016` **FAIL** (✗/✗) | `0.1859` **FAIL** (✗/✗) |
| `L2b_rep_vs_coloc` (48/2/24) | `ALL` | 0.4242 (`0.2545`) | `0.4269` **FAIL** (✗/✗) | `0.3868` **FAIL** (✗/✗) | `0.4204` **FAIL** (✗/✗) | `0.3801` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2818 (`0.1691`) | `0.3453` **FAIL** (✗/✗) | `0.2828` **FAIL** (✗/✗) | `0.3437` **FAIL** (✗/✗) | `0.2877` **FAIL** (✗/✗) |
| `L2c_skew_vs_unif` (24/2/0) | `ALL` | 0.3039 (`0.1823`) | `0.2385` **FAIL** (✗/✗) | `0.2331` **FAIL** (✗/✗) | `0.2367` **FAIL** (✗/✗) | `0.2317` **FAIL** (✗/✗) |
| `L2d_scale4x_wan40` (18/2/6) | `ALL` | 0.4080 (`0.2448`) | `0.4924` **FAIL** (✗/✗) | `0.3926` **FAIL** (✗/✗) | `0.4994` **FAIL** (✗/✗) | `0.3961` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2597 (`0.1558`) | `0.3515` **FAIL** (✗/✗) | `0.2905` **FAIL** (✗/✗) | `0.3519` **FAIL** (✗/✗) | `0.2983` **FAIL** (✗/✗) |

#### Fiksni `K = 12`

> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`, fiksni `K = 12`):** `KM-hard`: `dev_OOF=0.0878` → `B≤0.1678`; `KM-soft`: `dev_OOF=0.0778` → `B≤0.1578`; `FCM-hard`: `dev_OOF=0.0822` → `B≤0.1622`; `FCM-soft`: `dev_OOF=0.0723` → `B≤0.1523`.

| Prospektivni panel (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`A≤0,60×`) | `KM-hard` (B≤`0.1678`) | `KM-soft` (B≤`0.1578`) | `FCM-hard` (B≤`0.1622`) | `FCM-soft` (B≤`0.1523`) |
|---|---|---:|---|---|---|---|
| `L1_H3b_L1a_L1b` (36/3/36) | `ALL` | 0.6446 (`0.3868`) | `0.3610` **PARTIAL** (✓/✗) | `0.3830` **PARTIAL** (✓/✗) | `0.3585` **PARTIAL** (✓/✗) | `0.3816` **PARTIAL** (✓/✗) |
| `L1_H3a_L1c_L1d` (24/4/20) | `ALL` | 0.3499 (`0.2100`) | `0.4407` **FAIL** (✗/✗) | `0.3394` **FAIL** (✗/✗) | `0.4032` **FAIL** (✗/✗) | `0.3439` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1817 (`0.1090`) | `0.2358` **FAIL** (✗/✗) | `0.2114` **FAIL** (✗/✗) | `0.2247` **FAIL** (✗/✗) | `0.2133` **FAIL** (✗/✗) |
| `L2_all` (144/8/36) | `ALL` | 0.2886 (`0.1732`) | `0.2906` **FAIL** (✗/✗) | `0.2405` **FAIL** (✗/✗) | `0.2825` **FAIL** (✗/✗) | `0.2543` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2370 (`0.1422`) | `0.2602` **FAIL** (✗/✗) | `0.2036` **FAIL** (✗/✗) | `0.2524` **FAIL** (✗/✗) | `0.2188` **FAIL** (✗/✗) |
| `L2a_spill_agg_win` (54/4/6) | `ALL` | 0.2048 (`0.1229`) | `0.2212` **FAIL** (✗/✗) | `0.1873` **FAIL** (✗/✗) | `0.2340` **FAIL** (✗/✗) | `0.2018` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1789 (`0.1073`) | `0.2006` **FAIL** (✗/✗) | `0.1678` **FAIL** (✗/✗) | `0.2054` **FAIL** (✗/✗) | `0.1789` **FAIL** (✗/✗) |
| `L2b_rep_vs_coloc` (48/2/24) | `ALL` | 0.4242 (`0.2545`) | `0.4206` **FAIL** (✗/✗) | `0.3456` **FAIL** (✗/✗) | `0.3987` **FAIL** (✗/✗) | `0.3582` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2818 (`0.1691`) | `0.3473` **FAIL** (✗/✗) | `0.2460` **FAIL** (✗/✗) | `0.3410` **FAIL** (✗/✗) | `0.2721` **FAIL** (✗/✗) |
| `L2c_skew_vs_unif` (24/2/0) | `ALL` | 0.3039 (`0.1823`) | `0.2756` **FAIL** (✗/✗) | `0.2251` **FAIL** (✗/✗) | `0.2502` **FAIL** (✗/✗) | `0.2378` **FAIL** (✗/✗) |
| `L2d_scale4x_wan40` (18/2/6) | `ALL` | 0.4080 (`0.2448`) | `0.4205` **FAIL** (✗/✗) | `0.3534` **FAIL** (✗/✗) | `0.3920` **FAIL** (✗/✗) | `0.3758` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2597 (`0.1558`) | `0.3512` **FAIL** (✗/✗) | `0.2596` **FAIL** (✗/✗) | `0.3196` **FAIL** (✗/✗) | `0.2805` **FAIL** (✗/✗) |

#### Prospektivni H3b — neviđene kombinacije u `L1` i `L2` s dvojnom granicom ($E_{\min}^{\mathrm{hard}}$ vs $E_{\min}^{\mathrm{conv}}$) [v1_0_frozen]

| Panel | Kombinacija `(ragg,rep,wsp,rsp)` (`n`) | $K$ | $E_{\min}^{\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\min}^{\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `L1_H3b_L1a_L1b` | `(1, 1, 0, 0)` (18) | 6 | 0.2781 / 0.2781 | 0.2781 / 0.2781 | 0.2781 | 0.3040 | 0.2781 | 0.3012 |
| `L1_H3b_L1a_L1b` | `(1, 1, 1, 0)` (18) | 6 | 0.4474 / 0.4474 | 0.3990 / 0.3745 | 0.4474 | 0.4602 | 0.4474 | 0.4522 |
| `L1_H3b_L1a_L1b` | `(1, 1, 0, 0)` (18) | 12 | 0.2500 / 0.2718 | 0.1875 / 0.2407 | 0.2838 | 0.3058 | 0.2832 | 0.3047 |
| `L1_H3b_L1a_L1b` | `(1, 1, 1, 0)` (18) | 12 | 0.4327 / 0.4284 | 0.2500 / 0.2820 | 0.4382 | 0.4602 | 0.4338 | 0.4584 |
| `L1_H3a_L1c_L1d` | `(0, 0, 1, 0)` (8) | 6 | 0.2507 / 0.2507 | 0.1770 / 0.1646 | 0.4806 | 0.3406 | 0.4805 | 0.3245 |
| `L1_H3a_L1c_L1d` | `(0, 1, 0, 0)` (12) | 6 | 0.2507 / 0.2507 | 0.2402 / 0.2378 | 0.4828 | 0.4184 | 0.4834 | 0.4228 |
| `L1_H3a_L1c_L1d` | `(0, 0, 1, 0)` (8) | 12 | 0.2507 / 0.2504 | 0.1489 / 0.1647 | 0.4799 | 0.3099 | 0.3962 | 0.3439 |
| `L1_H3a_L1c_L1d` | `(0, 1, 0, 0)` (12) | 12 | 0.2507 / 0.2504 | 0.1727 / 0.1715 | 0.4829 | 0.4018 | 0.4674 | 0.3875 |
| `L2_all` | `(0, 0, 1, 0)` (6) | 6 | 0.2507 / 0.2507 | 0.1770 / 0.1646 | 0.4806 | 0.3285 | 0.3142 | 0.3118 |
| `L2_all` | `(0, 1, 0, 0)` (6) | 6 | 0.2507 / 0.2507 | 0.2402 / 0.2378 | 0.4828 | 0.4169 | 0.4834 | 0.4219 |
| `L2_all` | `(0, 1, 1, 0)` (6) | 6 | 0.4058 / 0.3849 | 0.3459 / 0.3199 | 0.4058 | 0.4816 | 0.3849 | 0.4414 |
| `L2_all` | `(1, 1, 0, 0)` (12) | 6 | 0.2781 / 0.2781 | 0.2781 / 0.2781 | 0.6333 | 0.5002 | 0.6469 | 0.4995 |
| `L2_all` | `(1, 1, 1, 0)` (6) | 6 | 0.4474 / 0.4474 | 0.3990 / 0.3745 | 0.5121 | 0.5588 | 0.4728 | 0.5214 |
| `L2_all` | `(0, 0, 1, 0)` (6) | 12 | 0.2507 / 0.2504 | 0.1489 / 0.1647 | 0.3300 | 0.2958 | 0.3962 | 0.3306 |
| `L2_all` | `(0, 1, 0, 0)` (6) | 12 | 0.2507 / 0.2504 | 0.1727 / 0.1715 | 0.4829 | 0.4009 | 0.4674 | 0.3847 |
| `L2_all` | `(0, 1, 1, 0)` (6) | 12 | 0.2500 / 0.2500 | 0.1722 / 0.1713 | 0.3370 | 0.4211 | 0.2589 | 0.3939 |
| `L2_all` | `(1, 1, 0, 0)` (12) | 12 | 0.2500 / 0.2718 | 0.1875 / 0.2407 | 0.6017 | 0.4513 | 0.5608 | 0.4759 |
| `L2_all` | `(1, 1, 1, 0)` (6) | 12 | 0.4327 / 0.4284 | 0.2500 / 0.2820 | 0.4422 | 0.5034 | 0.4422 | 0.5176 |

#### Po pojedinačnim metama na `L2_all` (sa stvarnim pozitivnim slučajevima repartition/spill/skew) [v1_0_frozen]

| $K$ | Metoda | `regional_agg` | `repartition` | `worker_spill` | `regional_spill` |
|---:|---|---:|---:|---:|---:|
| 6 | `KM-hard` | 0.3167 | 0.1303 | 0.1302 | 0.7629 |
| 6 | `KM-soft` | 0.2657 | 0.1628 | 0.1456 | 0.6023 |
| 6 | `FCM-hard` | 0.3200 | 0.1258 | 0.0857 | 0.7662 |
| 6 | `FCM-soft` | 0.2628 | 0.1542 | 0.1402 | 0.6118 |
| 12 | `KM-hard` | 0.3554 | 0.1753 | 0.0226 | 0.7459 |
| 12 | `KM-soft` | 0.2417 | 0.1582 | 0.1361 | 0.5312 |
| 12 | `FCM-hard` | 0.3331 | 0.1236 | 0.1260 | 0.6784 |
| 12 | `FCM-soft` | 0.2703 | 0.1373 | 0.1401 | 0.5819 |

### v1.1-zscore (`zscore`)

#### Fiksni `K = 6`

> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`, fiksni `K = 6`):** `KM-hard`: `dev_OOF=0.0345` → `B≤0.1145`; `KM-soft`: `dev_OOF=0.0446` → `B≤0.1246`; `FCM-hard`: `dev_OOF=0.0406` → `B≤0.1206`; `FCM-soft`: `dev_OOF=0.0505` → `B≤0.1305`.

| Prospektivni panel (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`A≤0,60×`) | `KM-hard` (B≤`0.1145`) | `KM-soft` (B≤`0.1246`) | `FCM-hard` (B≤`0.1206`) | `FCM-soft` (B≤`0.1305`) |
|---|---|---:|---|---|---|---|
| `L1_H3b_L1a_L1b` (36/3/36) | `ALL` | 0.6446 (`0.3868`) | `0.3852` **PARTIAL** (✓/✗) | `0.4097` **FAIL** (✗/✗) | `0.3860` **PARTIAL** (✓/✗) | `0.4144` **FAIL** (✗/✗) |
| `L1_H3a_L1c_L1d` (24/4/20) | `ALL` | 0.3499 (`0.2100`) | `0.4133` **FAIL** (✗/✗) | `0.3047` **FAIL** (✗/✗) | `0.4137` **FAIL** (✗/✗) | `0.3077` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1817 (`0.1090`) | `0.2367` **FAIL** (✗/✗) | `0.1710` **FAIL** (✗/✗) | `0.2366` **FAIL** (✗/✗) | `0.1763` **FAIL** (✗/✗) |
| `L2_all` (144/8/36) | `ALL` | 0.2886 (`0.1732`) | `0.2784` **FAIL** (✗/✗) | `0.2175` **FAIL** (✗/✗) | `0.2784` **FAIL** (✗/✗) | `0.2216` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2370 (`0.1422`) | `0.2376` **FAIL** (✗/✗) | `0.1831` **FAIL** (✗/✗) | `0.2375` **FAIL** (✗/✗) | `0.1876` **FAIL** (✗/✗) |
| `L2a_spill_agg_win` (54/4/6) | `ALL` | 0.2048 (`0.1229`) | `0.2162` **FAIL** (✗/✗) | `0.1644` **FAIL** (✗/✗) | `0.2164` **FAIL** (✗/✗) | `0.1669` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1789 (`0.1073`) | `0.1904` **FAIL** (✗/✗) | `0.1456` **FAIL** (✗/✗) | `0.1904` **FAIL** (✗/✗) | `0.1482` **FAIL** (✗/✗) |
| `L2b_rep_vs_coloc` (48/2/24) | `ALL` | 0.4242 (`0.2545`) | `0.4082` **FAIL** (✗/✗) | `0.3053` **FAIL** (✗/✗) | `0.4083` **FAIL** (✗/✗) | `0.3069` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2818 (`0.1691`) | `0.3287` **FAIL** (✗/✗) | `0.2208` **FAIL** (✗/✗) | `0.3289` **FAIL** (✗/✗) | `0.2243` **FAIL** (✗/✗) |
| `L2c_skew_vs_unif` (24/2/0) | `ALL` | 0.3039 (`0.1823`) | `0.2186` **FAIL** (✗/✗) | `0.2124` **FAIL** (✗/✗) | `0.2180` **FAIL** (✗/✗) | `0.2217` **FAIL** (✗/✗) |
| `L2d_scale4x_wan40` (18/2/6) | `ALL` | 0.4080 (`0.2448`) | `0.5348` **FAIL** (✗/✗) | `0.3489` **FAIL** (✗/✗) | `0.5353` **FAIL** (✗/✗) | `0.3518` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2597 (`0.1558`) | `0.3530` **FAIL** (✗/✗) | `0.2327` **FAIL** (✗/✗) | `0.3533` **FAIL** (✗/✗) | `0.2367` **FAIL** (✗/✗) |

#### Fiksni `K = 12`

> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`, fiksni `K = 12`):** `KM-hard`: `dev_OOF=0.0357` → `B≤0.1157`; `KM-soft`: `dev_OOF=0.0455` → `B≤0.1255`; `FCM-hard`: `dev_OOF=0.0396` → `B≤0.1196`; `FCM-soft`: `dev_OOF=0.0484` → `B≤0.1284`.

| Prospektivni panel (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`A≤0,60×`) | `KM-hard` (B≤`0.1157`) | `KM-soft` (B≤`0.1255`) | `FCM-hard` (B≤`0.1196`) | `FCM-soft` (B≤`0.1284`) |
|---|---|---:|---|---|---|---|
| `L1_H3b_L1a_L1b` (36/3/36) | `ALL` | 0.6446 (`0.3868`) | `0.2674` **PARTIAL** (✓/✗) | `0.3716` **PARTIAL** (✓/✗) | `0.2744` **PARTIAL** (✓/✗) | `0.3668` **PARTIAL** (✓/✗) |
| `L1_H3a_L1c_L1d` (24/4/20) | `ALL` | 0.3499 (`0.2100`) | `0.4118` **FAIL** (✗/✗) | `0.2836` **FAIL** (✗/✗) | `0.4114` **FAIL** (✗/✗) | `0.2966` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1817 (`0.1090`) | `0.2358` **FAIL** (✗/✗) | `0.1477` **FAIL** (✗/✗) | `0.2343` **FAIL** (✗/✗) | `0.1561` **FAIL** (✗/✗) |
| `L2_all` (144/8/36) | `ALL` | 0.2886 (`0.1732`) | `0.2793` **FAIL** (✗/✗) | `0.1977` **FAIL** (✗/✗) | `0.2694` **FAIL** (✗/✗) | `0.1989` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2370 (`0.1422`) | `0.2387` **FAIL** (✗/✗) | `0.1642` **FAIL** (✗/✗) | `0.2343` **FAIL** (✗/✗) | `0.1641` **FAIL** (✗/✗) |
| `L2a_spill_agg_win` (54/4/6) | `ALL` | 0.2048 (`0.1229`) | `0.2154` **FAIL** (✗/✗) | `0.1486` **FAIL** (✗/✗) | `0.2143` **FAIL** (✗/✗) | `0.1521` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.1789 (`0.1073`) | `0.1898` **FAIL** (✗/✗) | `0.1318` **FAIL** (✗/✗) | `0.1888` **FAIL** (✗/✗) | `0.1337` **FAIL** (✗/✗) |
| `L2b_rep_vs_coloc` (48/2/24) | `ALL` | 0.4242 (`0.2545`) | `0.4072` **FAIL** (✗/✗) | `0.2856` **FAIL** (✗/✗) | `0.4073` **FAIL** (✗/✗) | `0.2855` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2818 (`0.1691`) | `0.3277` **FAIL** (✗/✗) | `0.2008` **FAIL** (✗/✗) | `0.3273` **FAIL** (✗/✗) | `0.1972` **FAIL** (✗/✗) |
| `L2c_skew_vs_unif` (24/2/0) | `ALL` | 0.3039 (`0.1823`) | `0.2253` **FAIL** (✗/✗) | `0.1858` **FAIL** (✗/✗) | `0.2095` **FAIL** (✗/✗) | `0.1862` **FAIL** (✗/✗) |
| `L2d_scale4x_wan40` (18/2/6) | `ALL` | 0.4080 (`0.2448`) | `0.5329` **FAIL** (✗/✗) | `0.3257` **FAIL** (✗/✗) | `0.4193` **FAIL** (✗/✗) | `0.3178` **FAIL** (✗/✗) |
| ↳ *samo poznati* | `KNOWN_COMBOS` | 0.2597 (`0.1558`) | `0.3515` **FAIL** (✗/✗) | `0.2102` **FAIL** (✗/✗) | `0.3512` **FAIL** (✗/✗) | `0.2055` **FAIL** (✗/✗) |

#### Prospektivni H3b — neviđene kombinacije u `L1` i `L2` s dvojnom granicom ($E_{\min}^{\mathrm{hard}}$ vs $E_{\min}^{\mathrm{conv}}$) [v1_1_zscore]

| Panel | Kombinacija `(ragg,rep,wsp,rsp)` (`n`) | $K$ | $E_{\min}^{\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\min}^{\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `L1_H3b_L1a_L1b` | `(1, 1, 0, 0)` (18) | 6 | 0.2704 / 0.2720 | 0.2403 / 0.2429 | 0.2704 | 0.3811 | 0.2720 | 0.3827 |
| `L1_H3b_L1a_L1b` | `(1, 1, 1, 0)` (18) | 6 | 0.4591 / 0.4614 | 0.2822 / 0.2853 | 0.5000 | 0.4383 | 0.5000 | 0.4461 |
| `L1_H3b_L1a_L1b` | `(1, 1, 0, 0)` (18) | 12 | 0.2500 / 0.2583 | 0.1875 / 0.2172 | 0.2724 | 0.3727 | 0.2864 | 0.3591 |
| `L1_H3b_L1a_L1b` | `(1, 1, 1, 0)` (18) | 12 | 0.2623 / 0.2623 | 0.1941 / 0.1967 | 0.2623 | 0.3705 | 0.2623 | 0.3745 |
| `L1_H3a_L1c_L1d` | `(0, 0, 1, 0)` (8) | 6 | 0.2521 / 0.2508 | 0.1542 / 0.1493 | 0.3957 | 0.2871 | 0.3970 | 0.2891 |
| `L1_H3a_L1c_L1d` | `(0, 1, 0, 0)` (12) | 6 | 0.2521 / 0.2508 | 0.1778 / 0.1731 | 0.4839 | 0.3609 | 0.4839 | 0.3640 |
| `L1_H3a_L1c_L1d` | `(0, 0, 1, 0)` (8) | 12 | 0.2501 / 0.2501 | 0.1111 / 0.1111 | 0.3933 | 0.2711 | 0.3930 | 0.2889 |
| `L1_H3a_L1c_L1d` | `(0, 1, 0, 0)` (12) | 12 | 0.2501 / 0.2501 | 0.1687 / 0.1687 | 0.4828 | 0.3374 | 0.4827 | 0.3486 |
| `L2_all` | `(0, 0, 1, 0)` (6) | 6 | 0.2521 / 0.2508 | 0.1542 / 0.1493 | 0.3670 | 0.2705 | 0.3684 | 0.2724 |
| `L2_all` | `(0, 1, 0, 0)` (6) | 6 | 0.2521 / 0.2508 | 0.1778 / 0.1731 | 0.4839 | 0.3585 | 0.4839 | 0.3613 |
| `L2_all` | `(0, 1, 1, 0)` (6) | 6 | 0.2500 / 0.2500 | 0.1770 / 0.1728 | 0.2500 | 0.3016 | 0.2500 | 0.2933 |
| `L2_all` | `(1, 1, 0, 0)` (12) | 6 | 0.2704 / 0.2720 | 0.2403 / 0.2429 | 0.7166 | 0.4662 | 0.7173 | 0.4681 |
| `L2_all` | `(1, 1, 1, 0)` (6) | 6 | 0.4591 / 0.4614 | 0.2822 / 0.2853 | 0.5000 | 0.4321 | 0.5000 | 0.4336 |
| `L2_all` | `(0, 0, 1, 0)` (6) | 12 | 0.2501 / 0.2501 | 0.1111 / 0.1111 | 0.3641 | 0.2446 | 0.3641 | 0.2594 |
| `L2_all` | `(0, 1, 0, 0)` (6) | 12 | 0.2501 / 0.2501 | 0.1687 / 0.1687 | 0.4828 | 0.3354 | 0.4827 | 0.3464 |
| `L2_all` | `(0, 1, 1, 0)` (6) | 12 | 0.2500 / 0.2500 | 0.1627 / 0.1627 | 0.2500 | 0.2941 | 0.2500 | 0.3056 |
| `L2_all` | `(1, 1, 0, 0)` (12) | 12 | 0.2500 / 0.2583 | 0.1875 / 0.2172 | 0.7143 | 0.4424 | 0.6020 | 0.4312 |
| `L2_all` | `(1, 1, 1, 0)` (6) | 12 | 0.2623 / 0.2623 | 0.1941 / 0.1967 | 0.5000 | 0.4089 | 0.5000 | 0.4114 |

#### Po pojedinačnim metama na `L2_all` (sa stvarnim pozitivnim slučajevima repartition/spill/skew) [v1_1_zscore]

| $K$ | Metoda | `regional_agg` | `repartition` | `worker_spill` | `regional_spill` |
|---:|---|---:|---:|---:|---:|
| 6 | `KM-hard` | 0.3647 | 0.1236 | 0.0001 | 0.7813 |
| 6 | `KM-soft` | 0.2669 | 0.1152 | 0.0659 | 0.5181 |
| 6 | `FCM-hard` | 0.3654 | 0.1236 | 0.0000 | 0.7809 |
| 6 | `FCM-soft` | 0.2667 | 0.1129 | 0.0672 | 0.5329 |
| 12 | `KM-hard` | 0.3635 | 0.1235 | 0.0001 | 0.7837 |
| 12 | `KM-soft` | 0.2661 | 0.1219 | 0.0728 | 0.4264 |
| 12 | `FCM-hard` | 0.3380 | 0.1244 | 0.0001 | 0.7579 |
| 12 | `FCM-soft` | 0.2539 | 0.1242 | 0.0742 | 0.4356 |

## 4. Stabilnost klastera na `L2d` (`4×` skala i `WAN = 40 ms`, vanjska shema `logistika`)

| Verzija | Prelaz (`n` putanja) | Medijan `z`-pomaka | `K=6` slaganje (`KM` / `FCM`) | `K=6` TVD | `K=12` slaganje (`KM` / `FCM`) | `K=12` TVD |
|---|---|---:|---|---:|---|---:|
| `v1_0_frozen` | `scale_4x` (9) | `1.4948` | 100.0% / 100.0% | `0.0682` | 66.7% / 66.7% | `0.0888` |
| `v1_0_frozen` | `wan_40ms` (9) | `0.0000` | 100.0% / 100.0% | `0.0000` | 100.0% / 100.0% | `0.0000` |
| `v1_1_zscore` | `scale_4x` (9) | `0.4187` | 100.0% / 100.0% | `0.0176` | 100.0% / 66.7% | `0.0223` |
| `v1_1_zscore` | `wan_40ms` (9) | `0.0000` | 100.0% / 100.0% | `0.0000` | 100.0% / 100.0% | `0.0000` |

## 5. Dopunska operativna studija `L3` (8 memorijskih krivih: `6` worker + `2` koordinator)

> **Ograda o veličini uzorka (`live_manifest.md §4`):** worker korelacija računa se nad samo **`6` krivih (`15` parova)**; koordinatorove krive (`M2_s1`, `M2_s2`) analiziraju se isključivo deskriptivno.
> **Metodološki ispravak mjere promjene:** `δ(T_b, T_0) = (T_b − T_0)/(T_b + T_0) ∈ [−1, 1]` predstavlja **bezdimenzionalnu simetričnu relativnu promjenu**, a **NE** obični procentualni pad `Δ% = (T_b − T_0)/T_0 × 100%` (npr. obični pad od `−50,3%` daje `δ = −0,34`, a obični pad vremena od `−19,6%` daje `δ = −0,11`). Ispod su prikazane obje mjere.
> **Tačna klasifikacija krivih:** **`7/8`** krivih ostvaruje bilo kakvo smanjenje spilla (`M1_s1` kreće i ostaje na `0`), **`5/8`** ima najmanje jedan djelimični međukorak (`0 < T_b < T_0`: `M3_s1`, `M4_s1`, `M3_s2`, `M4_s2`, `M2_s2`), a **`3/8`** ima najmanje dva djelimična međukoraka (`M3_s2`, `M4_s2`, `M2_s2`).

### 5.1. Fizičke krive odziva (`raw_work_bytes` kroz `64K → 256K → 1M → 4M → 16M`)

| Kriva (sloj) | Međukor. | `64K` | `256K` | `1M` | `4M` | `16M` | Simetrična `δ_phys` (bezdim.) | Obični pad `Δ%_phys` | Simetrična `δ_time` | Obični `Δ%_time` |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---|
| `M1_s1` (T_w_bytes) | 0 | 0.00M | 0.00M | 0.00M | 0.00M | 0.00M | `+0.00, +0.00, +0.00, +0.00` | `N/A, N/A, N/A, N/A` | `-0.03, +0.04, +0.05, -0.00` | `-5.5%, +7.8%, +9.9%, -0.9%` |
| `M1_s2` (T_w_bytes) | 0 | 6.14M | 0.00M | 0.00M | 0.00M | 0.00M | `-1.00, -1.00, -1.00, -1.00` | `-100.0%, -100.0%, -100.0%, -100.0%` | `-0.05, -0.06, -0.05, -0.08` | `-9.3%, -11.1%, -10.3%, -14.9%` |
| `M3_s1` (T_w_bytes) | 1 | 11.08M | 5.51M | 0.00M | 0.00M | 0.00M | `-0.34, -1.00, -1.00, -1.00` | `-50.3%, -100.0%, -100.0%, -100.0%` | `-0.02, -0.02, -0.02, -0.01` | `-4.4%, -3.6%, -4.4%, -2.0%` |
| `M3_s2` (T_w_bytes) | 2 | 26.26M | 22.72M | 8.96M | 0.00M | 0.00M | `-0.07, -0.49, -1.00, -1.00` | `-13.5%, -65.9%, -100.0%, -100.0%` | `-0.02, -0.02, -0.03, -0.05` | `-3.7%, -4.4%, -5.6%, -8.6%` |
| `M4_s1` (T_w_bytes) | 1 | 12.12M | 4.61M | 0.00M | 0.00M | 0.00M | `-0.45, -1.00, -1.00, -1.00` | `-62.0%, -100.0%, -100.0%, -100.0%` | `-0.06, -0.05, -0.06, -0.08` | `-11.5%, -9.2%, -10.7%, -14.5%` |
| `M4_s2` (T_w_bytes) | 2 | 58.71M | 51.73M | 5.57M | 0.00M | 0.00M | `-0.06, -0.83, -1.00, -1.00` | `-11.9%, -90.5%, -100.0%, -100.0%` | `-0.03, -0.10, -0.10, -0.11` | `-5.4%, -17.5%, -17.9%, -19.6%` |
| `M2_s1` (T_c_bytes) | 0 | 0.64M | 0.00M | 0.00M | 0.00M | 0.00M | `-1.00, -1.00, -1.00, -1.00` | `-100.0%, -100.0%, -100.0%, -100.0%` | `+0.03, -0.02, -0.04, -0.02` | `+5.5%, -3.4%, -7.2%, -3.8%` |
| `M2_s2` (T_c_bytes) | 2 | 8.13M | 6.44M | 3.78M | 0.00M | 0.00M | `-0.12, -0.37, -1.00, -1.00` | `-20.8%, -53.5%, -100.0%, -100.0%` | `+0.08, +0.00, -0.01, -0.00` | `+17.1%, +0.2%, -2.4%, -0.7%` |

### 5.2. Spearmanova korelacija udaljenosti početnog profila (`64K`) i krive odziva (`6` worker krivih / `15` parova)

| Prediktor početnog stanja (`64K`) | Spearman $\rho$ vs fizički odziv $\delta(T_w)$ | Spearman $\rho$ vs vremenski odziv $\delta(t_{\mathrm{reg}})$ |
|---|---:|---:|
| `v1_0_P_core_8D` | `+0.0393` | `+0.1929` |
| `v1_1_P_core_8D` | `+0.5036` | `+0.4071` |
| `v1_0_FCM6_TVD` | `+0.0000` | `—` |
| `v1_1_FCM6_TVD` | `+0.5821` | `—` |
| `baseline_init_spill_plus_rep` | `+0.6321` | `+0.6893` |

## 6. Revizija efektivnog `work_mem` po slojevima i ograničenja izvedbe (iz sačuvanih tragova)

### 6.1. Šta sačuvani tragovi stvarno potvrđuju o efektivnom `work_mem` i GUC postavkama

- **Regionalni koordinatori (`3` čvora) i workeri (`6` čvorova):** u **`324/324`** (koordinatori) i **`324/324`** (workeri) glavnih arhiva (kao i u **`29/29`** odn. **`29/29`** pilot arhiva), live `pg_settings` snimak **`context_snapshot.content.postgres_settings_by_scope.node_snapshots`** zabilježio je tačno planirani `work_mem` (`64`, `256`, `1024`, `4096`, `16384` ili `65536` KiB, `source = 'database user'`), `max_parallel_workers_per_gather = 0`, `hash_mem_multiplier = 2` i `block_size = 8192` (`324/324`). To je nezavisno potvrđeno u `block_audits.json` (`guc_pre == guc_post` na **`16/16`** blokova u svježim `psql` sesijama) te opaženom izolacijom spilla po sloju (`L2a 64M/64K` vs `64K/64M`; `L3_wrk` vs `L3_reg`).
- **Poznati PG18 defekt u `target_backends` (`324/324` glavnih i `29/29` pilot snimaka):** polje `target_backends.*.effective_settings` koje emituje C ekstenzija (`event.c:850`) serijalizovalo je numeričke GUC-ove (`work_mem`, `block_size`, `hash_mem_multiplier`, `max_parallel_workers_per_gather`) kao `'0'` (isti defekt već zabilježen za raniju logističku kampanju u `feature_contract.md §3`). Prema tome, direktno očitavanje efektivnog `work_mem`-a iz samog `target_backends` polja **nije bilo dostupno** ni u pilotu ni u glavnoj kampanji; potvrda za regionalni i worker sloj oslanja se na `node_snapshots` + `block_audits.json` (a `block_size = 8192` je u svim snimcima razriješen iz `node_snapshots`).
- **GAC čvor (`eu-analytics-1`) — precizna granica dokaza:** `node_snapshots['eu-analytics-1']` prikazuje serversku podrazumijevanu vrijednost (`work_mem = 4096 KiB`, `max_parallel = 2`, `source = 'default'` u `324/324` snimaka) jer GAC nije mijenjan putem `ALTER ROLE`, nego preko `session_settings` po zahtjevu kontroleru. U sačuvanim arhivama `source/collector-bundle.json -> execution_context.declared_session_settings` (i lokalni `intent.json`) potvrđuje da je za svih **`324/324`** izvršenja predano `work_mem=64MB, max_parallel_workers_per_gather=0, hash_mem_multiplier=2`, koje kontroler primjenjuje u `execution.py:731/841`; uz to je u svih **`324/324`** GAC planova opaženo **`0`** paralelnih `Gather`/`Gather Merge` operatora i **`0`** GAC spillova. Ipak, budući da je `target_backends.gac` serijalizovao `'0'`, a `trace-document.json -> declared_session_overrides` ostao prazan (`324/324`), za GAC sloj dokaz počiva na deklarisanim sesijskim postavkama kontrolera i odsustvu `Gather`/spilla, a ne na direktnom backend očitavanju `SHOW work_mem`.
- **Prisustvo `citus_internal_stage_plan` u live snimcima:** `L1` (`144/180` sirovih putanja, `T_c_internal > 0`: `0`), `L2` (`261/432`, `T_c_internal > 0`: `27`, isključivo unutrašnji: `0`, max `6.33` MiB), `L3` (`360/360`, `T_c_internal > 0`: `36`, max `6.94` MiB).

### 6.2. Dokumentovana ograničenja randomizacije, zagrijavanja i tehničkog pilota

- **Randomizacija redoslijeda:** (1) Redoslijed svih `16` blokova bio je **fiksan** (`L1 → L2 → L3_wrk 64K..16M → L3_reg 64K..16M`); posebno, memorijski koraci u `L3` rasli su monotono uzlazno, a nisu randomizovani. (2) Unutar svakog bloka izvršena je **stratifikovana randomizacija po krugovima** (`svi r1`, zatim `svi r2`, zatim `svi r3`), a ne puna randomizacija parova `(stanje, ponavljanje)`. (3) Nakon kratkog prekida i nastavka na ulazu u blok `L2_64M_64M_wan40` (između `+44,3 min` i `+45,4 min`), `run_live_campaign.py` ponovo je inicijalizovao `random.Random(20261125)` i preskočio završene blokove 1–5 bez pomjeranja generatora, pa su blokovi 6–16 i dalje nasumično izmiješani po krugovima, ali s novim stanjem RNG-a u odnosu na neprekinutu reprodukciju istog seeda.
- **Zagrijavanje (`warmup`):** svih `108` zagrijavanja izvršeno je direktno preko `psql` na GAC-u omotano u `SELECT count(*) FROM (<sql>) _w` (izvan Citracer kontrolera), u jednoj seriji na početku bloka prije 1. kruga (`wm_span` do `198,8 s`, razmak do `r1` `2,5–34,7 s`), bez zasebnog ponovnog zagrijavanja pred krugove `r2` i `r3`. Omotavanje u `count(*)` zagrijava regionalne poglede i PG keševe, ali može blago izmijeniti završni GAC plan sortiranja u odnosu na izvorni upit.
- **Tehnički pilot (`pilot/`):** završio je **`8.6` minuta** prije prvog glavnog izvršenja i nikada nije evaluiran zamrznutim modelima (`setup_and_pilot.py` je provjeravao samo fizičke mehanizme i SHA-256 jednakost rezultata). Ograničenja: (1) pilot je izvršio po `1` ponavljanje na podskupu od `29` stanja nad **istim** `live25_l1`/`live25_l2`/`live25_l2_4x` shemama i pogledima (ne na posebnoj pilot-bazi); (2) zbog PG18 defekta u `target_backends`, automatski ispis `reg_wm`/`wrk_wm` u `pilot_mechanism_audit.json` bio je prazan (efektivni budžeti pilota potvrđeni su iz `node_snapshots` na svih `29/29` snimaka).

## 7. Deterministički baseline direktnog očitavanja iz `P_core 8D` (referenca gubitka informacije bez treniranja)

> **Svrha reference (bez treniranja modela):** u `P_core 8D` tri ciljne osobine imaju direktne nenegativne fizičke pokazatelje (`D_rep_over_W > 0`, `Tw_over_W > 0`, `Tc_over_W > 0`). Poređenjem njihove determinističke greške sa zamrznutim prototipskim modelima egzaktno se mjeri **gubitak informacije nastao kompresijom u `K` prototipova i pristrasnošću trening kataloga**. Četvrta osobina (`regional_agg_present`) nije direktan prag jednog pokazatelja, pa je uz čistu 3-ciljnu referencu prikazan i hibridni 4-ciljni baseline s konstantnom `D1_dev` prevalencijom za `regional_agg` (`0.1881`).

- **Tačnost determinističkog 3-ciljnog očitavanja (`rep`, `wsp`, `rsp`) kroz sve skupove:** **`0,0000` Brier score** (**`0` neslaganja nad `2123` kanonskih `state-path` zapisa** kroz `D1_dev`, sve `D2_retro_*`, `L1` i `L2`!).

| Skup (`n` / `fam`) | **Det. 3-cilja** (`rep,wsp,rsp`) | `v1.0 K=6` 3-cilja (`KMh`/`KMs`) | `v1.1 K=6` 3-cilja (`KMh`/`KMs`) | `v1.1 K=12` 3-cilja (`KMh`/`KMs`) | **Hibrid 4-cilja** (`3 det + prev`) | `v1.1 K=6` 4-cilja (`KMh`/`KMs`) | `v1.1 K=12` 4-cilja (`KMh`/`KMs`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `D1_dev` (1180/20) | **`0.0000`** | 0.0592 / 0.0688 | 0.0186 / 0.0263 | 0.0175 / 0.0210 | **`0.0395`** | 0.0259 / 0.0348 | 0.0248 / 0.0289 |
| `D2_retro_topo_all` (233/11) | **`0.0000`** | 0.0922 / 0.0896 | 0.0666 / 0.0779 | 0.0821 / 0.0658 | **`0.0542`** | 0.0582 / 0.0804 | 0.0784 / 0.0593 |
| `D2_retro_panel_h3_panel` (42/2) | **`0.0000`** | 0.3042 / 0.3037 | 0.3099 / 0.2417 | 0.1810 / 0.2206 | **`0.1258`** | 0.2348 / 0.2351 | 0.1369 / 0.2104 |
| `D2_retro_param_regime_sig_blind` (144/4) | **`0.0000`** | 0.2047 / 0.1896 | 0.1493 / 0.1234 | 0.1490 / 0.1087 | **`0.0088`** | 0.1681 / 0.1191 | 0.1653 / 0.1063 |
| `D2_retro_panel_mixture` (240/8) | **`0.0000`** | 0.1880 / 0.1644 | 0.1361 / 0.1264 | 0.1289 / 0.1136 | **`0.1063`** | 0.1772 / 0.1647 | 0.1721 / 0.1495 |
| `D2_retro_panel_diff_loc` (8/2) | **`0.0000`** | 0.3832 / 0.3195 | 0.3861 / 0.2926 | 0.4090 / 0.2786 | **`0.1648`** | 0.4076 / 0.3109 | 0.4249 / 0.3064 |
| `D2_retro_log_logistika` (72/12) | **`0.0000`** | 0.1991 / 0.1965 | 0.1813 / 0.1374 | 0.1810 / 0.1203 | **`0.0868`** | 0.1651 / 0.1329 | 0.1649 / 0.1214 |
| `L1_H3b_L1a_L1b` (36/3) | **`0.0000`** | 0.4763 / 0.4739 | 0.3449 / 0.4185 | 0.3536 / 0.3873 | **`0.1648`** | 0.3852 / 0.4097 | 0.2674 / 0.3716 |
| `L1_H3a_L1c_L1d` (24/4) | **`0.0000`** | 0.5874 / 0.4640 | 0.5118 / 0.3802 | 0.5107 / 0.3529 | **`0.0088`** | 0.4133 / 0.3047 | 0.4118 / 0.2836 |
| `L2_all` (144/8) | **`0.0000`** | 0.3097 / 0.2733 | 0.2696 / 0.2127 | 0.2712 / 0.1864 | **`0.0693`** | 0.2784 / 0.2175 | 0.2793 / 0.1977 |

- **Tumačenje:** na vanjskom prospektivnom skupu `L2_all`, samo prototipsko sažimanje na 3 direktno čitljive fizičke osobine uvodi gubitak od **`0.2696–0.2712`** (`KM-hard` `v1.1`) odn. **`0.1864–0.2127`** (`KM-soft` `v1.1`) u odnosu na determinističkih **`0,0000`**, pri čemu je dominantan uzrok pristrasnost zamrznutog kataloga na `regional_spill`. Čak i uz trivijalnu konstantu za `regional_agg`, 4-ciljni hibrid (`0.0693`) ostaje `2.9×` do `4.0×` tačniji od zamrznutih `v1.1` prototipskih modela na `L2_all` (`0,1977–0,2793`), što kvantitativno potvrđuje da prototipsko grupisanje služi samo kao gruba kompresija, a ne zamjena za direktno očitavanje fizičkih pokazatelja.

## 8. Revizija semantičkog grupisanja novih SQL familija i osjetljivost ponderisanja

Strukturni pregled SQL definicija u `setup_and_pilot.py` otkriva konkretna preklapanja među deklarisanim `logical_question_id` oznakama u `L2` (i srodnost predložaka u `L1`):
- **`LQ1_skew` (`v_l2c_q1_skew`, `v_l2c_q1_unif`, `12` putanja) ↔ `LQ1` (`v_lq1_partial`, `30` putanja):** identičan SQL upit `SELECT (depot * 100 + dispatch_day), sum(grams) FROM <kopija_shipments> GROUP BY 1`, razlika je samo u distribucijskoj tabeli (`posiljke_skew`/`posiljke_unif` vs `shipments`).
- **`LQ2_skew` (`v_l2c_q2_skew`, `v_l2c_q2_unif`, `12` putanja) ↔ `LQ3_raw_sort` (`9` putanja):** suprotno nazivu `LQ2_skew`, ne radi se o `shipments JOIN scans` upitu iz `LQ2`, već o istom skeniranju i filteru kao `LQ3_raw_sort` (`SELECT (depot * 32 + carrier), grams FROM <kopija_shipments> WHERE dispatch_day < 45`) bez završnog `ORDER BY`.
- **`LQ5` (`30` putanja) i `LQ6` (`24` putanja):** dijele isti obrazac spajanja `shipments JOIN otpreme_{prevoznik,coloc}`, uz različit filter (`dispatch_day < 40` vs `grams > 12000`), ključ grupisanja i agregiranu kolonu.
- **`L1` (`E_rep_agg_1..3`, `E_rep_gac_1..2`, `E_col_sp_1..2`):** unutar svakog podpanela upiti dijele iste parove tabela (`ev JOIN acct` ili `ev JOIN usr`) uz različite filtere, ključeve i agregacije.

### Osjetljivost `L2_all` (`v1.1-zscore` i `v1.0-frozen`) na spajanje srodnih SQL predložaka

| Verzija | $K$ | Grupisanje (`nf`) | `ALL`: `fam_trPrev` | `ALL`: `KM-hard` / `KM-soft` / `FCM-hard` / `FCM-soft` [statusi] | `KNOWN`: `KM-hard` / `KM-soft` [statusi] |
|---|---:|---|---:|---|---|
| `v1_1_zscore` | 6 | Originalno (`8` fam.) | 0.2886 | 0.2784(F) / 0.2175(F) / 0.2784(F) / 0.2216(F) | 0.2376(F) / 0.1831(F) |
| `v1_1_zscore` | 6 | Spajanje A: `LQ1_skew→LQ1` (`7`) | 0.2763 | 0.2740(F) / 0.2107(F) / 0.2741(F) / 0.2145(F) | 0.2274(F) / 0.1713(F) |
| `v1_1_zscore` | 6 | Spajanje B: `+LQ2_skew→LQ3` (`6`) | 0.2915 | 0.2920(F) / 0.2219(F) / 0.2921(F) / 0.2252(F) | 0.2455(F) / 0.1825(F) |
| `v1_1_zscore` | 6 | Spajanje C: `+LQ6→LQ5` (`5`) | 0.2631 | 0.2628(F) / 0.2024(F) / 0.2628(F) / 0.2062(F) | 0.2288(F) / 0.1748(F) |
| `v1_1_zscore` | 6 | Neponderisano (`144` putanja) | 0.3195 | 0.3174(F) / 0.2415(F) / 0.3175(F) / 0.2449(F) | 0.2547(F) / 0.1945(F) |
| `v1_1_zscore` | 12 | Originalno (`8` fam.) | 0.2886 | 0.2793(F) / 0.1977(F) / 0.2694(F) / 0.1989(F) | 0.2387(F) / 0.1642(F) |
| `v1_1_zscore` | 12 | Spajanje A: `LQ1_skew→LQ1` (`7`) | 0.2763 | 0.2747(F) / 0.1911(F) / 0.2676(F) / 0.1940(F) | 0.2282(F) / 0.1529(F) |
| `v1_1_zscore` | 12 | Spajanje B: `+LQ2_skew→LQ3` (`6`) | 0.2915 | 0.2922(F) / 0.2028(F) / 0.2833(F) / 0.2044(F) | 0.2460(F) / 0.1638(F) |
| `v1_1_zscore` | 12 | Spajanje C: `+LQ6→LQ5` (`5`) | 0.2631 | 0.2633(F) / 0.1835(F) / 0.2566(F) / 0.1858(F) | 0.2297(F) / 0.1564(F) |
| `v1_1_zscore` | 12 | Neponderisano (`144` putanja) | 0.3195 | 0.3177(F) / 0.2218(F) / 0.3051(F) / 0.2220(F) | 0.2555(F) / 0.1753(F) |
| `v1_0_frozen` | 6 | Originalno (`8` fam.) | 0.2886 | 0.2980(F) / 0.2622(F) / 0.2844(F) / 0.2610(F) | 0.2531(F) / 0.2227(F) |
| `v1_0_frozen` | 6 | Spajanje A: `LQ1_skew→LQ1` (`7`) | 0.2763 | 0.2938(F) / 0.2558(F) / 0.2787(F) / 0.2550(F) | 0.2425(F) / 0.2106(F) |
| `v1_0_frozen` | 6 | Spajanje B: `+LQ2_skew→LQ3` (`6`) | 0.2915 | 0.3101(F) / 0.2707(F) / 0.2978(F) / 0.2698(F) | 0.2621(F) / 0.2252(F) |
| `v1_0_frozen` | 6 | Spajanje C: `+LQ6→LQ5` (`5`) | 0.2631 | 0.2829(F) / 0.2460(F) / 0.2691(F) / 0.2460(F) | 0.2454(F) / 0.2137(F) |
| `v1_0_frozen` | 6 | Neponderisano (`144` putanja) | 0.3195 | 0.3350(F) / 0.2941(F) / 0.3244(F) / 0.2923(F) | 0.2718(F) / 0.2373(F) |
| `v1_0_frozen` | 12 | Originalno (`8` fam.) | 0.2886 | 0.2906(F) / 0.2405(F) / 0.2825(F) / 0.2543(F) | 0.2602(F) / 0.2036(F) |
| `v1_0_frozen` | 12 | Spajanje A: `LQ1_skew→LQ1` (`7`) | 0.2763 | 0.2767(F) / 0.2328(F) / 0.2733(F) / 0.2459(F) | 0.2419(F) / 0.1906(F) |
| `v1_0_frozen` | 12 | Spajanje B: `+LQ2_skew→LQ3` (`6`) | 0.2915 | 0.2957(F) / 0.2458(F) / 0.2896(F) / 0.2595(F) | 0.2620(F) / 0.2026(F) |
| `v1_0_frozen` | 12 | Spajanje C: `+LQ6→LQ5` (`5`) | 0.2631 | 0.2694(F) / 0.2244(F) / 0.2671(F) / 0.2382(F) | 0.2450(F) / 0.1939(F) |
| `v1_0_frozen` | 12 | Neponderisano (`144` putanja) | 0.3195 | 0.3248(F) / 0.2668(F) / 0.3153(F) / 0.2824(F) | 0.2778(F) / 0.2156(F) |

- **Zaključak provjere osjetljivosti:** spajanje `LQ1_skew → LQ1` (`7` fam.), dodatno spajanje `LQ2_skew → LQ3_raw_sort` (`6` fam.), najstrože spajanje `+ LQ6 → LQ5` (`5` fam.) i neponderisani `state-path` prosjek pomjeraju `famBS` za samo `0,004–0,015` (odn. do `+0,024`–`+0,038` neponderisano), ali **ne mijenjaju nijedan H3a status (`svi ostaju FAIL` i na `ALL` i na `KNOWN_COMBOS`) niti poredak metoda (`soft < hard`, `v1.1 < v1.0`, `KM-soft ≈ FCM-soft`)**. Isto važi i za spajanje `L1` predložaka u `3` grube familije (svi statusi ostaju identični).

## 9. Konsolidovani zaključci istraživačkih hipoteza i operativne studije `L3`

| Predmet | Konsolidovani ishod | Sažetak empirijskog pokrića (offline + prospektivna live faza) |
|---|---|---|
| **H1** | **Djelimično potvrđena uz snažnu prospektivnu podršku** | Relativni pokazatelji na nivou regionalne putanje (`P_core 8D`) jasno nadmašuju sirove apsolutne (`B1`) i vremenske (`B0`) metrike te uklanjaju sljepoću globalnih sažetaka na heterogenim izvršenjima (`H1b`). Na `D1_dev` (`nf = 8`) prednost u AUROC nad `log1p`-apsolutnim `B2` nije statistički ustanovljena (CI obuhvata nulu), ali uz `7,2×` bolju skalnu stabilnost (`zscore`). Na prospektivnom `L2` skupu `B3_match_8D` (`zscore`) vodi i objedinjeno (`0,9855` vs `0,9565`), i na isključivo skalnim `P2` parovima (`0,9710` vs `0,9130`, `Sep 8,2×` vs `2,8×`), i na zajedničkim SQL familijama (`0,9583` vs `0,8333` za `nf = 2`), uz ključni nalaz da naknadno skaliranje (`zscore` vs `median_iqr`) snažno utiče na geometriju prostora. |
| **H2** | **Primarno nepotvrđena uz korist mekog dekodiranja u određenim zadacima** | Primarni kriterij superiornosti FCM-a nad K-meansom na mješovitim režimima (`Δ_H2`, $K \in \{2,4,6\}$) nije potvrđen ni pod `v1.0` (`−0,0093 [−0,0280, +0,0074]`) ni pod `v1.1` (`+0,0141 [−0,0111, +0,0356]`), a numerička vjernost koordinata (MAE) dosljedno favorizuje tvrde modele. Međutim, `2 × 2` ablacija otkriva specifičnu korist **mekog dekodiranja** (posebno `KM-soft`, bez potrebe za FCM centrima) u očuvanju E1 sličnosti dekodiranog prostora, smanjenju greške na vanjskoj shemi (`L2_all`: `−0,061` do `−0,082` Brier) i probijanju donje granice tvrdog kataloga $E_{\min}^{\mathrm{hard}}$ na dijelu neviđenih kombinacija (uz dokumentovane kontraprimjere). Determinističko 3-ciljno očitavanje (`0,0000`) pokazuje značajan gubitak informacije usljed same prototipske kompresije. |
| **H3** | **Opšta generalizacija nepotvrđena, uz potvrđenu stabilnost u određenim uslovima** | Opšta zero-refit generalizacija preko nove domene i neviđenih kombinacija nije potvrđena: svi `L2` i `L1c/L1d` prospektivni paneli dobijaju `FAIL` za oba zamrznuta modela (dominantno zbog `81,6%` `regional_spill = 1` pristrasnosti `D1_dev` kataloga, koju skaler sam ne može ukloniti). Istovremeno je jasno potvrđena stabilnost pod specifičnim kontrolisanim uslovima: `100%` topološko slaganje i `PASS` za `v1.1` na `2→6` workera i `3→4` regiona, `PASS` na `h3_panel` `KNOWN_COMBOS`, `100%` stabilnost (`TVD = 0,0000`) pod `WAN 40 ms`, `100%` stabilnost (`K=6`) pri `4×` skaliranju na `L2d` (`v1.1`) i gotovo bezgrešan zero-refit prenos `worker_spill` na `L2` (`0,0001` Brier pod `v1.1`). |
| **L3** | **Bez ustanovljene dodatne koristi nad jednostavnim ciljanim baselineom** | U dopunskoj operativnoj studiji (`8` krivih: `7/8` sa smanjenjem spilla, `5/8` s `≥1` i `3/8` s `≥2` djelimična međukoraka), `v1.1-zscore` ispravlja kolaps `v1.0` (`ρ = +0,504` za `P_core 8D`, `+0,582` za `FCM6 TVD` naspram `+0,039`/`+0,000` na `6` worker krivih / `15` parova), ali jednostavni dvodimenzionalni ciljani baseline (`log1p(Tw_0) + repartition`) ostvaruje višu rang-korelaciju i prema fizičkom (`+0,632`) i prema vremenskom odzivu (`+0,689`). |
