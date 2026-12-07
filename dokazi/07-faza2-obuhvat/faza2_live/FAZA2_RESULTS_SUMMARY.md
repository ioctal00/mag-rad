# Faza 2 — Prospektivni rezultati namjenskog benchmarka bez spilla (TPC-H-inspirisana kampanja, 168 mjerenih izvršenja)

> **Metodološki status:** Strogo prospektivna *zero-refit* evaluacija prema zaključanom protokolu `PROTOKOL_FAZA2_SPILL_FREE_TPCH.md` (`v2.0-frozen`, SHA-256 verifikovan prije izvršavanja). Svi skaleri (`faza2_scalers_freeze.json`) fiksirani su isključivo na razvojnom skupu `D1_dev` (`n = 1.180`), a postojeći `8D` prototipovi (`model_freeze_v1_1_zscore.json`) preuzeti su bez ponovnog treniranja (nijedan `11D` klaster model nije treniran). Postojeći dokazni paketi (`dokazi/01–06`) nisu mijenjani.

---

## 1. Integritet kampanje, tehnički pilot i obnova klastera

- **Tehnički pilot (`local/live-faza2-tpch/pilot/`, strogo odvojen, bez računanja metrika reprezentacija):**
  - Prvi prolaz pilota (`pilot_mechanism_audit_v1_pre_fix.json`) otkrio je dva čisto tehnička problema: (1) `WITH inc AS MATERIALIZED` na `D1/D2/D3_late_proj_S2` materijalizovao je ~`79 MB` na GAC-u i premašio `work_mem = 64MB` (GAC spill), dok zamjena direktnim streaming `UNION ALL` podupitom spušta GAC memoriju na `32 kB` bez spilla (potvrđeno `EXPLAIN (VERBOSE, ANALYZE, BUFFERS)` i stvarnim `Remote SQL`); (2) `lineitem_skew` prvobitno nije sadržavala kolonu `l_payload`, što je unosilo neželjenu 7,4× razliku broja heap blokova (`A_w`) u Scenariju C.
  - Nakon obje tehničke ispravke (dodavanje `l_payload` `STORAGE PLAIN` u `lineitem_skew` i streaming `UNION ALL` u Scenariju D / `DF1`), ponovljeni pilot potvrdio je **`56/56` stanja s nultim spillom (`T_w = T_c = T_GAC = 0`)**, `28/28` tačnih kanonskih multiset `result_sha256` ekvivalentnosti, `0` nedostajućih `11D` mjera, `0` nedovršenih FDW tokova i potvrđen `Remote SQL` (uska naspram široke projekcije te ne-potiskiv lokalni `Foreign Scan` filter na `DF1`).
- **Glavna kampanja (`local/live-faza2-tpch/main/`, 9,6 minuta, potpuno randomizovan redoslijed `seed = 20261126`):**
  - Ukupno **`168/168`** mjerenih izvršenja (`56` stanja × `3` ponavljanja = `504` sirove regionalne putanje): **`144`** izvršenja osnovnog panela (Scenariji `A, B, C, D`: `48` stanja) + **`24`** izvršenja unaprijed registrovanog pomoćnog FDW-G5 kontrolnog podpanela (`D_g5_filter`, `D_g5_fetch`: `8` stanja).
  - **Kvalitet mjerenja:** `168/168` SHA-256 potvrđenih arhiva, **`0/504`** putanja sa privremenim upisom na bilo kojem sloju ($T_w = T_c = T_{\mathrm{GAC}} = 0$), **`0/504`** nedostajućih `8D`/`11D` putanja (`100,0%` potpunost), **`0/504`** nedovršenih FDW putanja (`C_drained = true` svuda).
  - **Memorijska konfiguracija (`block_audits.json`, potvrđeno svježim konekcijama prije i poslije):** koordinatori `work_mem = 64MB`, `citus.max_adaptive_executor_pool_size = 4`, workeri `work_mem = 32MB`, GAC `work_mem = 64MB`, svuda `max_parallel_workers_per_gather = 0`, `hash_mem_multiplier = 2`.
  - **Obnova klastera (`restoration_verified.json`):** svih 10 čvorova vraćeno u početno stanje bez `faza2_*` shema i uz identične postavke prema `before_cluster_state.json`.

---

## 2. Potvrda ostvarenih fizičkih mehanizama (medijani EU putanje po 3 ponavljanja)

| Scenarij / familija | Strategija 1 (`S1 → S2`) | Strategija 2 (`S1 → S2`) | Ostvareni fizički kontrast (nezavisno od 11D rezultata) |
|---|---|---|---|
| **A1** (`Q6` `l_shipdate`) | `Index Scan` (16), $A_w = 297 \to 1.342$ | `Seq Scan` (16), $A_w = 9.257 \to 36.954$ | Identični $W, R_g, B$; **27×–31×** više pročitanih 8 KiB blokova |
| **A2** (`Q12` `l_receiptdate`) | `Index Scan` (16), $A_w = 392 \to 1.206$ | `Seq Scan` (16), $A_w = 9.254 \to 36.954$ | Identični $W, R_g, B$; **24×–31×** više pročitanih blokova |
| **A3** (`Q14` `lineitem ⋈ part`) | `Index Scan` (16) + `Seq(part)` (16), $A_w = 576 \to 2.388$ | `Seq Scan` (32), $A_w = 9.612 \to 37.306$ | Identični $W, R_g, B$; **16×–17×** više blokova (ali fiksni `part` čini 64k redova u $W$!) |
| **B1–B3** (`Q3/Q5/Q10` redoslijed) | `(C_sel ⋈ O) ⋈ L`: $J_{\mathrm{agg}} = 48\text{k} \to 192\text{k}$ | `(O ⋈ L) ⋈ C`: $J_{\mathrm{agg}} = 960\text{k} \to 3{,}84\text{M}$ | `Hash Join` (32–48); **20,0×** veći stvarni JOIN međutok uz gotovo identičan $W$ ($\pm 2{,}3\%$) i $\mathrm{DRF}$ |
| **C1–C3** (`Q1/Q3/Q6` skew) | `unif` (`citus_shards` 50/50), $W_{\max}/W = 0{,}50$, $\mathrm{ISF}_W \le 0{,}01$ | `skew` (`dist_skew_key`, 80% na 1 shardu), $W_{\max}/W = 0{,}91$, $\mathrm{ISF}_W = 0{,}83$ | **100% identični poslovni podaci i broj stranica** ($A_w$: `36.930` vs `36.931`); čist pomak raspodjele rada |
| **D1–D3** (`Q1/Q6/Q12` širina FDW) | `Remote SQL: SELECT k, v ...`, $B/R_g \approx 20\text{–}21\text{ B/red}$ | `Remote SQL: SELECT k, v, payload ...`, $B/R_g \approx 538\text{ B/red}$ | Identični $W, R_g = C, A_w, J_{\mathrm{agg}}, K_f$; **25,6×–26,8×** veći TCP volumen $B$ za isti rezultat |
| **DF1** (`G5` kasni filter) | `Remote SQL` sa filterom, $R_f = 0$, $R_f/C = 0{,}000$ | `Remote SQL` bez filtera + lokalni `Filter:`, $R_f/C = 0{,}900$ | **90,0%** prenesenih redova lokalno odbačeno na GAC `Foreign Scan` čvoru |
| **DF2** (`G5` `fetch_size`) | `fetch_size = 10000`, $R_g = 420$, $K_f = 1$, $C/(K_f S_f) = 0{,}042$ | `fetch_size = 50`, $R_g = 420$, $K_f = 9$, $C/(K_f S_f) = 0{,}933$ | **9×** više FDW kursor poziva pri identičnih 420 regionalnih redova na oba obima |

---

## 3. Glavni rezultati: primarni `A–B–C–D` kriterij i `3 × 2` matrica (`zscore`, bez refita)

Primarni kriterij mjeri udio zadovoljenih od **sva četiri anchor-triplet poređenja** $d(A,B) < d(A,C)$, $d(B,A) < d(B,D)$, $d(C,D) < d(C,A)$ i $d(D,C) < d(D,B)$, agregirano najprije po SQL familiji (`12` tripleta = 4 nejednakosti × 3 regiona), pri čemu se jednake udaljenosti (`ties`) broje strogo kao **neuspjeh** (`0`):

| Reprezentacija (`zscore`, fiksirani `D1_dev` skaleri) | **Osnovna 4 (`nf=12`)** | **A: Pristup** (`Index/Seq`) | **B: JOIN tok** (`20× J`) | **C: Skew** (`50/50 vs 91/9`) | **D: Širina FDW** (`26× B`) | **DF1: Filter** (`R_f/C`) | **DF2: Fetch** (`C/KfSf`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `B0_time_fdw` (vremenska) | `35,4%` | `72,2%` (`1,59×`) | `36,1%` (`1,01×`) | `0,0%` (`0,15×`) | `33,3%` (`0,95×`) | `0,0%` (`0,77×`) | `0,0%` (`0,12×`) |
| `B1_match_8D` (apsolutna 8D) | `18,8%` | `0,0%` (`0,00×`) | `0,0%` (`0,03×`) | `75,0%` (`2,64×`) | `0,0%` (`0,00×`) | `75,0%` (`1,55×`) | `0,0%` (`0,03×`) |
| `B1_match_11D` (apsolutna 11D) | `72,9%` | `75,0%` (`1,40×`) | `75,0%` (`1,40×`) | `75,0%` (`2,10×`) | `66,7%` (`0,90×`) | `75,0%` (`1,32×`) | `0,0%` (`0,03×`) |
| `B2_match_8D` (log-aps. 8D) | `26,4%` | `0,0%` (`0,00×`) | `5,6%` (`0,02×`) | `100,0%` (`1,85×`) | `0,0%` (`0,00×`) | `100,0%` (`2,47×`) | `100,0%` (`1,33×`) |
| **`B2_match_11D`** (log-aps. 11D) | **`48,6%`** | `88,9%` (`1,31×`) | **`5,6%` (`0,53×`)** | `100,0%` (`1,55×`) | **`0,0%` (`0,63×`)** | `100,0%` (`2,18×`) | `100,0%` (`1,09×`) |
| **`P_core_8D`** (`eq_coord` / `eq_group`) | **`25,0%`** | **`0,0%` (`0,00×`)** | **`0,0%` (`0,02×`)** | **`100,0%` (`5,70×`)** | **`0,0%` (`0,00×`)** | **`100,0%` (`16,50×`)** | **`100,0%` (`4,74×`)** |
| **`P_cand_11D_BRg` (primarni 11D)** | **`97,9%`** | **`91,7%` (`20,13×`)** | **`100,0%` (`16,86×`)** | **`100,0%` (`5,69×`)** | **`100,0%` (`64,14×`*)** | **`100,0%` (`32,43×`)** | **`100,0%` (`4,71×`)** |
| `P_cand_11D_BW` (sekundarna kontrola) | `97,9%` | `91,7%` (`15,36×`) | `100,0%` (`17,05×`) | `100,0%` (`5,70×`) | `100,0%` (`16,19×`*) | `100,0%` (`32,35×`) | `100,0%` (`4,72×`) |
| \multicolumn{8}{l}{*Uz jednake grupne težine (`eq_group`), `11D-BRg` postiže `Sep = 89,17×` na `D_width` (vs `22,51×` za `11D-BW`) uz identičnih `97,9%` tripleta.} |

### Zamrznuti `8D` prototipovi (`v1.1-zscore`, rekonstruisani u zajedničkom `8D` fizičkom prostoru, bez refita)

| Zamrznuti `8D` prototipski model | Osnovna 4 | A / B / D (izvan 8D) | **C: Skew** (`Sep`, ties) | **DF1: Filter** (`Sep`, ties) | **DF2: Fetch** (`Sep`, ties) |
|---|---:|---|---:|---:|---:|
| **`frozen_v11_KM_hard_K6`** | `8,3%` | `0,0%` (`36/36` ties, `undef`) | **`33,3%`** (`undef`, **`24t`**) | `100,0%` (`inf`, `0t`) | **`0,0%`** (`undef`, **`12t`**) |
| **`frozen_v11_KM_soft_K6`** | `25,0%` | `0,0%` (`0t`) | **`100,0%`** (`16,62×`, `0t`) | **`100,0%`** (`20,65×`, `0t`) | **`100,0%`** (`9,87×`, `0t`) |
| **`frozen_v11_FCM_soft_K6`** | `25,0%` | `0,0%` (`0t`) | **`100,0%`** (`19,29×`, `0t`) | **`100,0%`** (`16,31×`, `0t`) | **`100,0%`** (`12,09×`, `0t`) |
| `frozen_v11_KM_hard_K12` | `25,0%` | `0,0%` (`36/36` ties, `undef`) | `100,0%` (`inf`, `0t`) | `100,0%` (`inf`, `0t`) | **`0,0%`** (`undef`, **`12t`**) |
| `frozen_v11_KM_soft_K12` | `25,0%` | `0,0%` (`0t`) | `100,0%` (`4,49×`, `0t`) | `100,0%` (`32,08×`, `0t`) | `100,0%` (`10,54×`, `0t`) |

Pod sekundarnim skalerom `median_iqr`, `P_cand_11D_BRg` zadržava identičnih **`97,9%`** na osnovna 4 scenarija i **`100,0%`** na `DF1`/`DF2` (dok `B2_match_11D` ostaje na `50,7%` i `0,0%` na `D_width`/`DF2`).

---

## 4. Pet ključnih naučnih zaključaka Faze 2

1. **Jasno razgraničenje fizičkog obuhvata `8D` profila (bez spilla):** postojeći `P_core 8D` sa **`100,0%`** tačnosti (nula neuspjeha i nula izjednačenja) razlikuje sve tri mehanizma unutar svog obuhvata čak i pri nultom spillu (`C_skew: 5,70×`, `DF1 kasni GAC filter: 16,50×`, `DF2 fetch_size: 4,74×`), ali je potpuno slijep (`0,0%`, `Sep = 0,00×–0,02×`) za strategiju skeniranja (`A`), unutrašnji JOIN međutok (`B`) i širinu FDW projekcije (`D`).
2. **Matrica `3 × 2` jasno razdvaja dodatne informacije od relativne normalizacije:** dodavanje tri nova sirova operanda (`B, A_w, J_agg`) bez relativne normalizacije (`B2_match_11D`) dostiže tek **`48,6%`** na osnovna 4 scenarija (`5,6%` na `B_join`, `0,0%` na `D_width`, `Sep = 0,53×–0,63×`) jer 4× skaliranje istovremeno pomjera sve apsolutne koordinate. Tek spoj proširenog obuhvata i relativne normalizacije (`P_cand_11D_BRg`) postiže **`97,9%`** (`13/14` familija sa `12/12 = 100%`, `Sep = 4,7×–64,1×`).
3. **Empirijska potvrda prednosti `B/R_g` nad `B/W`:** primarni kandidat `11D-BRg` ostvaruje četiri puta jače razdvajanje na širini FDW toka (`64,14×` naspram `16,19×` za `11D-BW`, odnosno `89,17×` naspram `22,51×` uz jednake grupne težine) i jače razdvajanje na strategiji pristupa (`20,13×` naspram `15,36×`) jer izbjegava spregu s promjenom `DRF`-a pri 4× skaliranju agregacija fiksnog broja grupa.
4. **Transparentno dokumentovana granica `A_w/W` pri asimetričnom skaliranju (`A3_q14_part`, `9/12`):** jedina tri neuspjela tripleta u čitavoj kampanji (`d(C,D) = 1,475 > d(C,A) = 0,630` u sva tri regiona) nastaju u familiji `A3_q14_part`, gdje fiksna referentna tabela `part` (`4.000` redova × 16 shardova = `64.000` redova) dominira nazivnikom $W$ (`65.200 → 68.800`), pa pri 4× rastu tabele `lineitem` omjer $A_w/W$ raste `3,68×` (`0,147 → 0,542`) na `Seq Scan` putanjama. To otkriva konkretno ograničenje skalne invarijantnosti $A_w/W$ pri spajanjima faktne i fiksne referentne tabele.
5. **Sažimanje u zamrznute `8D` prototipove potvrđuje vrijednost mekog dekodiranja bez refita:** na mehanizmima izvan `8D` (`A, B, D`) svaki deterministički `8D` model daje `0%` (granica ulaznog vektora, ne FCM-a). Međutim, na mehanizmima unutar `8D` bez spilla (`C_skew` i `DF2 fetch_size`), tvrdi **`KM-hard K = 6`** kolabira u izjednačenja (`33,3%` s `24` izjednačenja na `C_skew`, jer obje visoko-DRF familije `C1`/`C2` spaja u isti centar `C5`; i **`0,0%`** sa `12/12` izjednačenja na `DF2` čak i pri `K = 12`!), dok **`KM-soft K = 6`** i **`FCM-soft K = 6`** nad istim tim zamrznutim centrima čuvaju **`100,0%`** svih tripleta (`Sep = 9,9×–20,7×`) bez ikakvog ponovnog učenja.
