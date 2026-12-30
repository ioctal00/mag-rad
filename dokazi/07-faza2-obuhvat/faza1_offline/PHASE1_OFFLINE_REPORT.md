# Faza 1 — Offline rezultati: ablacija fizičkih grupa, jednake grupne težine, analize bez spilla i uz stalni spill te revizija 11D proširenja

> **Metodološki status:** Sve analize u ovom izvještaju predstavljaju **naknadne eksplorativne provjere nad postojećim arhiviranim tragovima** (`D1_dev`, `D2_retro_*` i prospektivna live kampanja `L1–L3`). Nijedan ranije zaključani artefakt (`v1.0-frozen`, `v1.1-zscore`), nijedan dokazni paket (`dokazi/01–06`) niti rukopis (`teorija/`) nisu mijenjani, nije pokretana nova infrastruktura i **nisu trenirani ni zamrzavani nikakvi `11D` modeli grupisanja** (Zahtjev #9).

Izvorni podaci i skripte nalaze se u `benchmarks/reprezentacije-v1/faza1_prosirivanje/`:
- `extract_11d_extension.py` → `extension_11d_raw_offline.csv`, `extension_11d_raw_live.csv`, `availability_11d_audit.json`
- `run_phase1_analyses.py` → `phase1_results.json`

---

## 1. Ablacija pet fizičkih grupa pokazatelja i kontrola jednakih grupnih težina (Zahtjev #1, odgovor na RQ4)

Postojećih osam koordinata profila `P_core 8D` grupisano je unaprijed prema fizičkom značenju u pet grupa (bez ikakve optimizacije težina):
- **`G1_reduction` (`|F| = 1`):** $\ln(1 + \mathrm{DRF})$
- **`G2_materialization` (`|F| = 3`):** $\ln(1 + T_w/W)$, $\ln(1 + T_{w,\max}/W)$, $\ln(1 + T_c/W)$
- **`G3_distribution` (`|F| = 1`):** $\mathrm{ISF}_W$
- **`G4_exchange` (`|F| = 1`):** $\ln(1 + D_{\mathrm{rep}}/W)$
- **`G5_fdw` (`|F| = 2`):** $\ln(1 + C/(K_f S_f))$, $R_f/C$

Upoređeni su puni `8D` profil s jednakim težinama koordinata (`eq_coord`: spill nosi 37,5% nominalne kvadratne težine), kontrola jednakih težina pet fizičkih grupa (`eq_group`: $w_j = 1/|F_{g(j)}|$, svaka grupa 20% nominalno) i pet *leave-one-group-out* ablacija nad **potpuno istim parovima** na `D1_dev` ($n = 1.180$ kanonskih putanja, $n_f = 8$ SQL familija, 20-struki OOF skaler bez curenja) i prospektivnoj vanjskoj shemi `L2` ($n = 144$, zamrznuti `D1_dev` skaler bez ponovnog podešavanja).

### 1.1. Rezultati pod `zscore` skalerom (razdvojeno po vrsti fizičke promjene)

| Varijanta `P_core` (`zscore`) | `D1` fam. AUROC | `D1` Sep ($P_3/P_2$) | `D1` po mehanizmu (AUROC vs `P2_scale`: `reg_agg` / `repart` / `w_sp` / `r_sp` / `skew_akt.`*) | `L2` skalno $P_2(9)$ vs $P_3(69)$ (Sep) | `L2` po mehanizmu (AUROC vs `P2_scale`: `agg` / `rep` / `w_sp` / `r_sp` / `L2c skew`) |
|---|---:|---:|---|---:|---|
| **`full_8D_eq_coord`** (referenca) | **0,9766** | 27,43× | `0,946` / `1,000` / `0,983` / `0,942` / **`1,000`** | **0,9710** (8,20×) | `0,889` / `1,000` / `1,000` / `1,000` / **`1,000`** |
| **`full_8D_eq_group`** (20% po grupi) | **0,9756** | **29,31×** | `0,931` / `1,000` / `0,966` / `0,932` / **`1,000`** | **0,9710** (4,74×) | `0,889` / `1,000` / `1,000` / `1,000` / **`1,000`** |
| `minus_G1_reduction` (bez `DRF`) | 0,9612 | 28,12× | `0,973` / `1,000` / `0,994` / `0,965` / `1,000` | 0,9807 (193,6×)** | `0,926` / `1,000` / `1,000` / `1,000` / `1,000` |
| `minus_G2_materialization` (bez spilla) | 0,9633 | 24,07× | `0,899` / `1,000` / **`0,685`** / **`0,815`** / `1,000` | **0,5217** (0,82×) | `0,667` / `1,000` / **`0,000`** / **`0,000`** / `1,000` |
| `minus_G3_distribution` (bez `ISF_W`) | 0,9739 | 28,05× | `0,944` / `1,000` / `0,977` / `0,943` / **`0,050`** | 0,9710 (8,21×) | `0,889` / `1,000` / `1,000` / `1,000` / **`0,083`** |
| `minus_G4_exchange` (bez `D_rep/W`) | 0,9766 | 26,25× | `0,946` / `0,941` / `0,983` / `0,942` / `1,000` | **0,7971** (4,85×) | `0,889` / **`0,500`** / `1,000` / `1,000` / `1,000` |
| `minus_G5_fdw` (bez FDW grupe) | **0,9840** | **84,38×** | `0,946` / `1,000` / `0,981` / `0,944` / `1,000` | 0,9710 (8,20×) | `0,889` / `1,000` / `1,000` / `1,000` / `1,000` |

*\*Napomena za `D1 skew_akt.`: u `D1_dev` od 40 `disperse_hot_shards` parova, 22 pripadaju drugom, neizmijenjenom regionu (`ISF_W` nepromijenjen, $|\Delta \mathrm{ISF}_W| \le 0{,}05$), dok tačno **18** aktivnih parova mijenja neravnomjernost ($|\Delta \mathrm{ISF}_W| \ge 0{,}10$).*
*\*\*Objašnjenje skoka `Sep = 193,6×` u `minus_G1_reduction` na `L2`: na `L2d_scale_4x`, upiti s fiksnim brojem grupa (`LQ1_partial`, `LQ5_rep_partial`) pri 4× rastu tabele imaju konstantan $R_g$ i 4× veći $W$, pa `DRF` raste 3,3×–4,0× i čini gotovo sav pomak na `P2_scale` (`med_P2_scale = 0,419` u `8D` naspram `0,018` bez `DRF`-a).*

### 1.2. Rezultati pod `median_iqr` skalerom (sažetak kontrole)

| Varijanta (`median_iqr`) | `D1` fam. AUROC | `D1` Sep | `L2` skalno $P_2(9)$ vs $P_3(69)$ (Sep) | `L2` (`agg` / `rep` / `w_sp` / `r_sp` / `L2c skew`) |
|---|---:|---:|---:|---|
| `full_8D_eq_coord` | 0,9509 | 12,89× | 0,9710 (2,48×) | `0,889` / `1,000` / `1,000` / `1,000` / `1,000` |
| `full_8D_eq_group` | 0,9541 | 11,84× | 0,9420 (2,21×) | `0,833` / `1,000` / `0,917` / `1,000` / `1,000` |
| `minus_G1_reduction` | **0,8998** | 14,48× | 0,9710 (46,12×) | `0,889` / `1,000` / `1,000` / `1,000` / `1,000` |
| `minus_G2_materialization` | 0,9375 | 10,53× | **0,5217** (0,82×) | `0,667` / `1,000` / **`0,000`** / **`0,000`** / `1,000` |
| `minus_G3_distribution` | 0,9529 | 20,13× | 0,9710 (2,49×) | `0,889` / `1,000` / `1,000` / `1,000` / **`0,083`** |
| `minus_G4_exchange` | 0,9509 | 12,71× | **0,7746** (2,42×) | `0,889` / **`0,435`** / `1,000` / `1,000` / `1,000` |
| `minus_G5_fdw` | 0,9651 | 26,44× | 0,9710 (2,45×) | `0,889` / `1,000` / `1,000` / `1,000` / `1,000` |

### 1.3. Četiri glavna zaključka iz Analize 1 (direktan, kvantitativan odgovor na RQ4)

1. **Glavni nalazi H1 nisu artefakt broja spill koordinata:** izjednačavanje nominalnih težina svih pet fizičkih grupa (20% svaka umjesto 37,5% za spill) ostavlja AUROC na `D1_dev` (`0,9756` vs `0,9766`, uz čak veći `Sep` `29,31×` vs `27,43×`) i na `L2` (`0,9710` vs `0,9710`, uz `1,000` na `rep`, `w_sp`, `r_sp` i `skew`) praktično nepromijenjenim. Niži ukupni `L2 Sep` (`4,74×` vs `8,20×`) potiče isključivo od smanjenja težine spill parova u `L2 P3`, dok na spill-free parovima `Sep` ostaje identičan (`8,2×`).
2. **Zbirni 4-bitni AUROC skriva stvarni doprinos pojedinih grupa — razdvajanje po mehanizmu je nužno:**
   - Uklanjanje **`G3_distribution` (`ISF_W`)** ostavlja zbirni `L2` AUROC na `0,9710`, ali na promjenama neravnomjernosti obara AUROC sa **`1,000` na `0,050` (`D1`) i `0,083` (`L2c`)**.
   - Uklanjanje **`G4_exchange` (`D_rep/W`)** na `D1_dev` jedva pomjera zbirni AUROC (`0,9766` jer repartition u `D1_dev` uvijek dolazi uz dvostruki spill), ali na prospektivnom `L2` (gdje postoji čisti repartition bez spilla!) obara `coloc_vs_rep` sa **`1,000` na `0,500`**.
   - Uklanjanje **`G2_materialization` (spill)** obara `L2` ukupno sa `0,9710` na `0,5217` (potpuni gubitak `w_sp = 0,000`, `r_sp = 0,000`), ali ne dira `rep` (`1,000`) ni `skew` (`1,000`).
3. **Senzitivnost `G5_fdw` (`C/(K_f S_f)`, `R_f/C`):** uklanjanje FDW grupe *podiže* `D1_dev` AUROC sa `0,9766` na `0,9840` (`Sep` sa `27,4×` na `84,4×`), a na `L2` nema učinka (`0,9710`), jer `C/(K_f S_f)` unosi blagu kvantizaciju pri promjeni obima, dok testni zadatak nije uključivao parove koji izoluju kasno GAC filtriranje ($R_f/C$) ili širinu WAN prenosa. To direktno potvrđuje recenzentovu hipotezu da evaluacija dosad nije bila dovoljno osjetljiva na FDW dimenziju.
4. **Ograničenje `DRF`-a pri 4× skaliranju agregacija s fiksnim brojem grupa:** kada se tabela poveća 4×, a broj grupa `GROUP BY` ostane konstantan, `DRF = W/R_g` prirodno raste 3,3×–4,0× i predstavlja najveći izvor ne-nultog pomaka u `P2_scale` na `L2d`.

---

## 2. Analiza bez spilla (`S0`) i uz stalnu pozadinu spilla (`S+`) (Zahtjev #2)

Da bismo direktno ispitali (a) može li profil razlikovati fizičke mehanizme bez ikakvog spilla (`S0`: $T_w = T_c = 0$ na obje strane) i (b) može li ih razlikovati kada je spill stalna, očekivana pozadina izvršenja kao na vrlo velikim bazama (`S+`: identičan nenulti binarni obrazac `(wsp, rsp) ∈ {(0,1), (1,0), (1,1)}` na obje strane), svi parovi razdvojeni su u stroge stratume (`zscore`, zamrznuti `D1_dev` skaler i zamrznuti `v1.1` `8D` prototipovi na `L2`):

| Stratum i skup parova | `n(P2, P3)` | `B2` (log-aps.) AUROC (Sep) | `8D_eq_coord` AUROC (Sep) | `8D_eq_group` AUROC (Sep) | `11D_eq_coord` AUROC (Sep) | Zamrznuti `8D` `KM-hard K6` | Zamrznuti `8D` `KM-soft K6` |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`D1_dev S0`** (bez spilla): `P2` vs `P3` core | `177, 0` | *nema `P3` parova* | — | — | — | — | — |
| **`D1_dev S0`** (bez spilla): `P2` vs `skew_akt.` | `177, 11` | `0,672` (2,0×) | **`1,000`** (6,3×) | **`1,000`** (6,6×) | **`1,000`** (6,3×) | *(in-sample izost.)* | *(in-sample izost.)* |
| **`D1_dev S+`** (stalni spill*): `P2_sc` vs `P3` ne-spill | `114, 307` | `0,878` (3,1×) | **`0,983`** (113,1×) | **`0,981`** (135,7×) | `0,978` (66,0×) | *(in-sample izost.)* | *(in-sample izost.)* |
| **`D1_dev S+`** (stalni spill): `P2_sc` vs `skew_akt.` | `114, 6` | `0,667` (1,2×) | **`1,000`** (83,9×) | **`1,000`** (118,7×) | **`1,000`** (45,6×) | *(in-sample izost.)* | *(in-sample izost.)* |
| **`L2 S0`** (bez spilla): `P2_sc` vs `P3` ne-spill | `9, 18` | `0,833` (2,7×) | `0,889` (8,2×) | `0,889` (8,2×) | **`1,000`** (5,1×) | **`0,500`** (0,0×) | **`0,944`** (10,0×) |
| **`L2 S0`** (bez spilla): `P2_sc` vs `L2c skew` | `9, 9` | `1,000` (2,0×) | **`1,000`** (7,5×) | **`1,000`** (7,5×) | **`1,000`** (4,6×) | `1,000` (0,0×) | **`1,000`** (17,3×) |
| **`L2 S+`** (stalni spill**): ref. `P2_sc` vs `P3` ne-spill | `9, 12` | `0,750` (1,4×) | **`1,000`** (2,8×) | **`1,000`** (2,6×) | **`1,000`** (2,7×) | **`0,625`** (0,0×) | **`1,000`** (5,2×) |
| **`L2 S+`** (stalni spill**): ref. `P2_sc` vs `L2c skew` | `9, 3` | `1,000` (1,7×) | **`1,000`** (7,5×) | **`1,000`** (7,4×) | **`1,000`** (4,6×) | **`0,500`** (0,0×) | **`1,000`** (12,7×) |

*\*Sastav `D1_dev S+`: `P2` čini `114` parova skaliranja pri stalnom `(0,1)` i `(1,1)` spillu; `P3` čini `307` ne-spill promjena (`reg_agg` i `repart`) pri identičnom obrascu spilla na obje strane (`(0,1)↔(0,1)` i `(1,1)↔(1,1)`).*
*\*\*Sastav `L2 S+`: `12` ne-spill `P3` parova (`6` `coloc_vs_rep` pri `(1,0)`, `3` `agg_locus` pri `(1,0)`, `3` `agg_locus` pri `(0,1)`) i `3` `L2c skew` para pri `(1,0)`. Pošto su svih 9 `L2d` parova 4× skaliranja bez spilla (`64M`), služe kao vanjska skala-referenca.*

### Ključni uvidi Analize 2

1. **Razvojni skup `D1_dev` ima nula spill-free `P3` parova u 4-bitnim oznakama (`P3 = 0` u `D1 S0`):** to egzaktno dokumentuje spill-dominaciju `D1_dev` i potvrđuje potrebu za namjenskom spill-free kampanjom.
2. **Kada je spill stalna pozadina (`S+`), relativni profil i dalje snažno razlikuje ostale mehanizme:** na `D1_dev S+` (`307` ne-spill parova uz identičan binarni spill) `8D` dostiže **`0,983` (`113,1×`)** (i **`135,7×`** uz jednake grupne težine) naspram `B2 = 0,878 (3,1×)`. Na prospektivnom `L2 S+` (`12` ne-spill i `3` skew para uz stalni spill) i `8D` i `11D` postižu **`1,000`**, dok `B2` pada na `0,750 (1,4×)`.
3. **Dramatična razlika tvrdih naspram mekih zamrznutih `8D` prototipova na `S0` i `S+`:** zamrznuti **`KM-hard K = 6`** potpuno kolabira na ne-spill razlikama bez spilla (`L2 S0`: **`0,500`**, `Sep = 0,0×`) i na skewu uz stalni spill (`L2 S+`: **`0,500`**), jer razne kombinacije bez regionalnog spilla sabija u isti klaster. Suprotno tome, **`KM-soft K = 6`** nad istim tim zamrznutim centrima čuva razliku u svim stratumima (`0,944 / 10,0×` na `L2 S0`, `1,000 / 5,2×` na `L2 S+` ne-spill, `1,000 / 12,7×` na `L2 S+` skew).

---

## 3. Kandidatsko `11D` proširenje: dostupnost na tri nivoa, precizna semantika i empirijska invarijantnost (Zahtjevi #3, #4 i #9)

### 3.1. Precizna semantika dodatnih koordinata
- **`B/W`** (dijagnostički poređen i sa **`B/R_g`**): prijemni FDW aplikacijski TCP bajtovi po osnovnoj emisiji (odnosno po regionalnom izlaznom redu $R_g$).
- **`A_w/W`** (*intenzitet logičkih buffer pristupa na workerima*, **ne** fizički diskovni I/O):
  $$A_w = \sum_{we \in \mathcal{W}(p)} \bigl(\mathrm{SharedHitBlocks}(\mathrm{root}_{we}) + \mathrm{SharedReadBlocks}(\mathrm{root}_{we})\bigr)$$
  u jedinicama 8 KiB blokova po osnovnoj emisiji $W$, čitano iz disjunktnih korijena `actual_worker_plan` (uključuje ponovljene pogotke istih stranica u kešu, indeksne skokove i unutrašnje petlje).
- **`J_agg/W`** (*agregirani vršni JOIN tok po osnovnoj emisiji*): za svaki worker zadatak $t \in \mathcal{W}(p)$ računa se najveća ukupna emisija $E(v) = \mathrm{ActualRows}(v)\cdot\mathrm{ActualLoops}(v)$ među stvarno izvršenim `JOIN` operatorima (`Hash Join`, `Merge Join`, `Nested Loop`), zatim se zbraja preko svih ekskluzivnih worker zadataka putanje (uključujući drugu fazu repartitiona gdje lokalni $W_i = 0$ bez dijeljenja nulom) i dodaje eventualni disjunktni vršni `JOIN` tok vanjskog regionalnog plana i jedinstvenih `citus_internal_stage_plan` podplanova: $J_{\mathrm{agg}} = J_{\mathrm{wrk}} + J_{\mathrm{coord}}$. Kada nijedan `JOIN` ne postoji, vrijednost je potvrđena `0`. Empirijski je provjeren i `J_max_single/W` (maksimum pojedinačnog zadatka) radi poređenja topološke osjetljivosti.

### 3.2. Zajednička dostupnost svih 11 koordinata na tri odvojena nivoa (100% 1-na-1 s `path_inventory.csv`, 0 neslaganja za $W$)

| Skup podataka | Nivo 1: sirove putanje (jedinstveni tragovi) | Nivo 2: ponavljanja (`partial 11D` gubici) | Nivo 3: kanonski state-path zapisi (`8D` / `11D` svi pon. opaženi) | Status neopaženih u `11D` (sirove / state-path) | Maks. opaženi $A_w/W$ i $J_{\mathrm{agg}}/W$ (coord JOIN) |
|---|---:|---:|---:|---|---|
| **Offline ukupno** | `3.947` (`1.958` tragova) | `1`–`5` pon., **`0` parcijalnih** | `1.963` (`1.951` / **`1.951`**, 99,39%) | `8` / `4` `undef_zero_denom`; `16` / `8` `missing` | $A_w/W \le 9{,}11$, **$J_{\mathrm{agg}}/W \le 0{,}999$** (`0` coord JOIN) |
| — `D1_dev` | `2.512` (`1.212` tragova) | `2`–`3` pon., **`0` parcijalnih** | `1.184` (`1.180` / **`1.180`**, 99,66%) | `8` / `4` `undef_zero_denom`; `0` `missing` | $A_w/W \le 4{,}28$, **$J_{\mathrm{agg}}/W \le 0{,}999$** (`0` coord JOIN) |
| — `D2_retro` | `1.435` (`746` tragova) | `1`–`5` pon., **`0` parcijalnih** | `779` (`771` / **`771`**, 98,97%) | `0` `undef_zero_denom`; `16` / `8` `missing` | $A_w/W \le 9{,}11$, **$J_{\mathrm{agg}}/W \le 0{,}984$** (`0` coord JOIN) |
| **Live `L1–L3`** | `972` (`324` tragova) | tačno `3` pon., **`0` parcijalnih** | `324` (`324` / **`324`**, **100,0%**) | `0` | $A_w/W \le 0{,}025$, **$J_{\mathrm{agg}}/W \le 0{,}778$** (`0` coord JOIN, `36.264/36.264` `Seq Scan`!) |

**Kritična dijagnostika pokrivenosti za Zahtjev #9:** dodavanje tri nove koordinate ne uvodi **nijednu jedinu dodatnu nedostajuću putanju** (identičnih `3.923/3.947` offline i `972/972` live). Međutim, u čitavom dosadašnjem razvojnom skupu `D1_dev` najveći $J_{\mathrm{agg}}/W$ iznosi tek **`0,999`** (nema nijednog exploding joina $J_{\mathrm{agg}}/W \gg 1$), a u čitavoj live kampanji `L1–L3` svih `36.264` skenova bili su `Seq Scan` ($A_w/W \le 0{,}025$). **Zbog toga u ovoj fazi opravdano NE treniramo niti zamrzavamo `11D` prototipske modele nad `D1_dev`.**

### 3.3. Empirijska provjera invarijantnosti novih koordinata (bez pretpostavki, Zahtjev #4)

| Prelaz okruženja (isti režim) | `B/W` med. $b/a$ [min, maks] ($\mathrm{med}|\Delta\ln|$) | `B/R_g` (dijagn.) med. $b/a$ [min, maks] | `A_w/W` med. $b/a$ [min, maks] ($\mathrm{med}|\Delta\ln|$) | `J_agg/W` med. $b/a$ [min, maks] ($n_{>0}$) | `J_max_single/W` med. $b/a$ [min, maks] |
|---|---|---|---|---|---|
| `D1_dev` skaliranje (`n = 144`) | `1,000` [`0,066`, `1,902`] (`0,0089`) | **`1,000` [`1,000`, `1,135`]** (`0,0000`) | **`0,998` [`0,844`, `1,029`]** (`0,0002`) | `1,019` [`1,004`, `1,902`] (`42`) | `1,019` [`1,004`, `1,903`] |
| `D2_retro` **`2→6` workera** (`n = 68`) | **`1,000` [`1,000`, `1,000`]** (`0,0000`) | **`1,000` [`1,000`, `1,000`]** (`0,0000`) | **`1,000` [`0,978`, `1,033`]** (`0,0000`) | `1,277` [`1,000`, `1,292`] (`5`*) | **`0,542` [`0,469`, `1,000`]** |
| `D2_retro` **`3→4` regiona** (`n = 69`) | `0,999` [`0,948`, `1,334`] (`0,0016`) | `0,996` [`0,948`, `1,000`] (`0,0037`) | `1,004` [`0,923`, `1,167`] (`0,0000`) | **`0,999` [`0,963`, `1,043`]** (`5`) | `1,014` [`0,986`, `1,062`] |
| `L2d` **`4×` skala** (`n = 9`) | **`0,315` [`0,260`, `1,000`]** (`0,6362`) | **`1,040` [`1,000`, `1,041`]** (`0,0374`) | `0,895` [`0,884`, `0,910`] (`0,0010`) | **`1,004` [`0,997`, `1,007`]** (`3`) | `0,997` [`0,958`, `1,002`] |
| `L2d` **`WAN 40 ms`** (`n = 9`) | `1,000` [`1,000`, `1,000`] (`0,0000`) | `1,000` [`1,000`, `1,000`] (`0,0000`) | `1,000` [`1,000`, `1,009`] (`0,0000`) | `1,004` [`1,000`, `1,010`] (`3`) | `1,007` [`1,000`, `1,039`] |

*\*Važan empirijski nalaz na `2→6` workera (`5` JOIN parova): na kolociranom spajanju (`28-colocated-mechanism`) `J_agg/W` je **tačno invarijantan (`0,693 → 0,693`, `1,000×`)**. Na četiri nekolocirana repartition spajanja (`15`, `16`, `24`, `27`), prelazak sa 2 na 6 workera mijenja broj odredišnih particija pa `J_max_single/W` pada gotovo na polovinu (**`0,542×`**), dok `J_agg/W` blago raste (**`1,28×`**, $+0{,}05$ u `log1p`). Dakle, `J_agg/W` je znatno stabilniji od `J_max_single/W`, ali **nije bezuslovno topološki invarijantan na repartition planovima**.*

### 3.4. Uporedni pregled reprezentacija `8D` naspram `11D` (samo na nivou reprezentacija, `zscore`)

| Reprezentacija (`zscore`) | `D1_dev` fam. AUROC (`nf = 8`) | `D1` med. $P_2$ (skala) / $P_3$ | `D1` Sep | `L2` skalno $P_2(9)$ vs $P_3(69)$ | `L2` med. $P_{2,\mathrm{sc}}$ / $P_3$ | `L2` Sep |
|---|---:|---|---:|---:|---|---:|
| `B2_match_8D` (log-aps.) | 0,9602 | `1,414` / `4,807` | 3,40× | 0,9130 | `1,899` / `5,107` | 2,69× |
| **`8D_eq_coord`** (postojeći) | **0,9766** | `0,178` (`0,192`) / `4,885` | 27,43× | 0,9710 | `0,419` / `3,434` | **8,20×** |
| **`8D_eq_group`** (5 grupa) | 0,9756 | `0,130` (`0,138`) / `3,797` | **29,31×** | 0,9710 | `0,419` / `1,983` | 4,74× |
| **`11D_eq_coord`** (`+B/W, A_w/W, J_agg/W`) | 0,9756 | `0,641` (`0,277`) / `5,427` | 8,47× | **1,0000** | `0,677` / `3,434` | 5,07× |
| `11D_eq_group` (8 grupa) | 0,9722 | `0,594` (`0,198`) / `4,566` | 7,69× | **1,0000** | `0,677` / `1,983` | 2,93× |
| *Dijagn. `11D_BRg_coord`* (`+B/R_g, A_w/W, J_agg/W`) | 0,9748 | `0,673` (`0,277`) / `5,331` | 7,92× | 0,9710 | **`0,430`** / `3,434` | **7,99×** |

**Ključno opažanje o kompromisu `B/W` naspram `B/R_g`:**
- U `11D` sa `B/W`, pošto vrijedi identitet $B/W = (B/R_g)/\mathrm{DRF}$, `B/W` je spregnut s `DRF`-om: pri 4× skaliranju agregacija fiksnog broja grupa (`LQ1_partial`, `LQ5_rep_partial` na `L2d`) `B/W` pada `3,3×–4,0×`, što povećava `L2 med_P2_sc` (`0,419 → 0,677`) i spušta `Sep` (`8,20× → 5,07×`), dok istovremeno podiže `L2` AUROC na `1,0000`.
- Nasuprot tome, **`B/R_g`** (FDW bajtovi po regionalnom izlaznom redu) mjeri čistu *širinu WAN reda* ortogonalno na `DRF`, pa na `L2d 4×` ostaje na `1,00×–1,04×` i čuva **`L2 Sep = 7,99×`** (praktično identično `8D`).
- Na `D1_dev`, pad ukupnog `Sep` sa `27,4×` (`8D`) na `8,5×` (`11D`) ne potiče od čistog skaliranja (`med_P2_sc` raste umjereno sa `0,192` na `0,277`), nego od toga što su u `D1_dev` kartezijanski `P2` parovi obuhvatali i parove s promijenjenim planom skeniranja (`Bitmap Heap Scan` / `Index Scan` vs `Seq Scan`) koji imaju isti 4-bitni potpis — koje `8D` nije razlikovao, a `A_w/W` u `11D` jest opazio!

---

## 4. Sažetak spremnosti za zajedničku odluku pred Fazu 2

1. **Sve tri offline kontrole dale su čiste, jake i neobojene nalaze** koji direktno odgovaraju na RQ4 i kritike recenzenta (uključujući i 100 TB scenario stalnog spilla `S+`).
2. **Dva otvorena pitanja za kratku zajedničku odluku prije zaključavanja Faze 2:**
   - **Pitanje A (WAN koordinata u `11D`):** da li kao primarni `11D` kandidat zaključati `B/W` (ukupni FDW prenos po skeniranom redu, kako je recenzent inicijalno predložio) uz `B/R_g` kao sekundarnu dijagnostičku varijantu, ili `B/R_g` kao primarnu (zbog 4× skalne invarijantnosti na agregacijama)? U priloženom nacrtu protokola predloženo je da `11D` sa `B/W` ostane primarni kandidat radi kontinuiteta s recenzentom, a `11D-BRg` unaprijed registrovana kontrola bez naknadnog biranja.
   - **Pitanje B (Treniranje `11D` prototipova):** s obzirom na to da `D1_dev` ima `0` exploding joinova (`max J_agg/W = 0,999`), predlažem da u Fazi 2 evaluiramo **isključivo reprezentacije** (`B0`, `B1`, `B2`, `8D` coord/group, `11D` coord/group) + postojeće **zamrznute `8D` prototipove** (`KM-hard`, `KM-soft`, `FCM-soft`), bez treniranja novih `11D` klaster-modela.

---

## 5. Dopunske offline provjere prije zamrzavanja Faze 2 (Korekcije recenzenta #2, #3, #7 i #10)

Izvorna skripta i rezultati: `run_phase1_prefreeze_audits.py` → `prefreeze_audits.json` (strogo read-only nad postojećim arhivama).

### 5.1. Matrica `3 × 2`: odvajanje efekta dodatnih fizičkih informacija od efekta relativne normalizacije (Korekcija #2)

Apsolutnim parnjacima `B1_match_8D` i `B2_match_8D` (11 izvornih operanada, koji već sadrže $W$ i $R_g$) dodana su tačno tri jedinstvena nova operanda ($B$, $A_w$, $J_{\mathrm{agg}}$ — ukupno **14 jedinstvenih operanada** bez dupliranja) radi formiranja `B1_match_11D` i `B2_match_11D` (`zscore`, OOF na `D1_dev`, zamrznuti `D1_dev` skaler na `L2`):

| Tip reprezentacije | `8D` (postojeće fizičke mjere): `D1` fam. AUROC (Sep) / `L2` sc. AUROC (Sep) | `11D` (proširene fizičke mjere): `D1` fam. AUROC (Sep) / `L2` sc. AUROC (Sep) |
|---|---|---|
| **Apsolutne (`B1`)** | `B1_match_8D`: `0,3333` (`0,99×`) / `0,0435` (`0,19×`) | `B1_match_11D`: `0,3482` (`1,03×`) / `0,0435` (`0,18×`) |
| **Log-apsolutne (`B2`)** | `B2_match_8D`: `0,9602` (`3,40×`) / `0,9130` (`2,69×`) | `B2_match_11D`: `0,9603` (`3,25×`) / `0,9130` (`2,38×`) |
| **Relativne (`P_rel`)** | **`P_core_8D`**: **`0,9766` (`27,43×`)** / `0,9710` (`8,20×`) | **`11D-BRg`**: `0,9748` (`7,92×`) / `0,9710` (`7,99×`) · *(`11D-BW`: `0,9756` (`8,47×`) / `1,0000` (`5,07×`))* |

Dodavanje tri nova sirova operanda u `B1`/`B2` ne otklanja njihovu skalu-osjetljivost: `B1_match_11D` ostaje na `0,348`/`0,044`, a `B2_match_11D` na `Sep = 3,25×`/`2,38×`. Prednost relativne normalizacije ostaje potpuno razdvojena od proširenja fizičkog obuhvata.

### 5.2. `S+` analiza uz potpuno uklanjanje svih spill koordinata i razdvajanje podobrazaca (Korekcija #3)

Provjera intenziteta spilla unutar `D1_dev S+` potvrđuje primjedbu recenzenta: iako je binarni obrazac `(wsp, rsp)` identičan na obje strane, medijan promjene intenziteta spilla veći je na `P3` nego na `P2_scale` (u `S+ (0,1)`: `med|Δln(1+Tc/W)| = 2,292` naspram `0,0005`; u `S+ (1,1)`: `med|Δln(1+Tw/W)| = 1,398` naspram `0,190`). Zato je poređenje ponovljeno s **potpuno uklonjenim svim spill koordinatama (`P_core_8D_no_spill` = `minus_G2_materialization`)**:

| Stratum (`zscore`) | `n(P2, P3)` | `B2_match_8D` | `B2_match_11D` | `8D` puni | **`8D_no_spill`** (bez G2) | **`8D_no_spill` eq_grp** | `11D-BRg` puni | **`11D-BRg_no_spill`** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`D1 S+` ukupno** (`P2_sc` vs `P3` ne-spill) | `114, 307` | `0,878` (`3,1×`) | `0,868` (`2,9×`) | `0,983` (`113,1×`) | **`0,967` (`105,2×`)** | **`0,967` (`131,4×`)** | `1,000` (`63,8×`) | **`1,000` (`60,4×`)** |
| — `D1 S+ (0,1)` samo reg. spill | `84, 169` | `0,783` (`2,5×`) | `0,761` (`2,5×`) | `1,000` (`251,9×`) | **`0,976` (`237,7×`)** | **`0,978` (`287,8×`)** | `1,000` (`224,8×`) | **`1,000` (`212,7×`)** |
| — `D1 S+ (1,1)` dvostruki spill | `30, 138` | `0,990` (`3,9×`) | `0,990` (`3,4×`) | `0,996` (`8,0×`) | **`1,000` (`9,2×`)** | **`1,000` (`9,2×`)** | `0,996` (`5,8×`) | **`0,998` (`5,4×`)** |
| **`D1 S+` skew** (`P2_sc` vs `skew_akt.`) | `114, 6` | `0,667` (`1,2×`) | `0,579` (`1,1×`) | `1,000` (`83,9×`) | **`1,000` (`83,9×`)** | **`1,000` (`118,7×`)** | `1,000` (`46,2×`) | **`1,000` (`46,7×`)** |
| **`L2 S+` (vanjska `S0` ref. skaliranja\*)**: ne-spill | `9, 12` | `0,750` (`1,4×`) | `0,750` (`1,4×`) | `1,000` (`2,8×`) | **`0,833` (`2,5×`)** | **`0,833` (`2,4×`)** | `1,000` (`2,8×`) | **`0,833` (`2,4×`)** |
| **`L2 S+` (vanjska `S0` ref. skaliranja\*)**: skew | `9, 3` | `1,000` (`1,7×`) | `1,000` (`1,5×`) | `1,000` (`7,5×`) | **`1,000` (`7,4×`)** | **`1,000` (`7,4×`)** | `1,000` (`7,3×`) | **`1,000` (`7,2×`)** |

*\*Napomena: svi `L2d` parovi 4× skaliranja (`n = 9`) potiču iz izvršenja bez spilla (`S0`), pa `L2 S+` predstavlja dopunsku analizu s vanjskom spill-free referencom skaliranja, a ne kontrolisano skaliranje unutar `S+` stratuma. Cijeli `S+` blok predstavlja ispitivanje karakterizacije uz konstantno prisustvo memorijskog mehanizma, a ne test skalabilnosti na produkcijskoj bazi od 100 TB.*

Ključni rezultat: i nakon potpunog uklanjanja sve tri spill koordinate, relativni profil u `D1_dev S+` čuva **`AUROC = 0,967` (`Sep = 105,2×` / `131,4×` eq_group)** (te **`1,000`** na `S+ (1,1)` i `1,000` na `S+ skew`), a na `L2 S+` ostaje na `0,833` (ne-spill) i `1,000` (skew), pokazujući transparentno da je mali dio razdvajanja na `2/12` `L2 S+` parova dolazio od prateće promjene intenziteta spilla, dok većinu razdvajanja nose ne-spill koordinate.

### 5.3. Empirijska dekompozicija pada `Sep`-a u `D1_dev` (`27,43×` → `7,92×` / `8,47×`, Korekcija #10)

Svih `3.030` `P2` parova u `D1_dev` razloženo je po strukturi operatora skeniranja/spajanja, faktoru varijacije i doprinosu kvadratu udaljenosti dodanih koordinata (`B/R_g`, `A_w/W`, `J_agg/W`):

| Podskup starih `D1_dev P2` parova (`n = 3.030`) | `n` (% `P2`) | `med d_8D` (`Sep`) | `med d_11D-BRg` (`Sep`) | `med d_11D-BW` | Dominantna dodana koord. pri $\Delta d > 0{,}10$ |
|---|---:|---:|---:|---:|---|
| **Svi `D1_dev P2` parovi** | `3.030` (100%) | `0,178` (`27,43×`) | `0,673` (`7,92×`) | `0,641` | `A_w/W`: 654, `B/R_g`: 544, `J_agg/W`: 28 |
| — Kontrolisano skaliranje (`data_scale`) | `144` (4,8%) | `0,192` (`25,42×`) | **`0,277` (`19,23×`)** | `0,277` | `J_agg/W`: 16 *(samo `active_users`)* |
| — Mrežni/FDW faktori (`wan`, `delay`, `bw`, `fetch`) | `132` (4,4%) | `0,000`–`0,249` | `0,000`–`0,249` | `0,000`–`0,249` | **`0` parova** (potpuna invarijantnost) |
| — **Promijenjen operator skeniranja (`scan_changed`)** | **`84`** (2,8%) | `0,139` (`35,04×`) | **`1,201` (`4,44×`)** | `1,078` | **`A_w/W`: 75**, `B/R_g`: 9 |
| &nbsp;&nbsp;&nbsp;• od toga direktni `Index/Bitmap ↔ Seq` flip | `66` (2,2%) | `0,124` (`39,29×`) | **`1,140` (`4,68×`)** | `1,069` | **`A_w/W`: 60**, `B/R_g`: 6 |
| — **Isti `Seq Scan`, različita selektivnost / `B/R_g` (`cross_env`)** | `2.670` (88,1%) | `0,189` | `0,707` | `0,677` | `A_w/W`: 579 (`event_filter_summary`), `B/R_g`: 535 (`event_raw_wide_sample`) |

Konkretni potvrđeni parovi unutar starog `P2` (isti 4-bitni potpis, stvarno različito fizičko izvršenje):
1. **Promjena operatora skeniranja (`dba_local_memory_topk`, 4-bit `(0,0,0,1)`):** `shard-008` (`Bitmap Heap Scan`, $A_w/W = 0{,}508$) naspram `shard-010` (`Seq Scan`, $A_w/W = 0{,}0186$): $d_{8D} = 0{,}223 \to d_{11D\text{-}BR_g} = 1{,}797$ (8× rast); `shard-003` (`Seq Scan`, $A_w/W = 0{,}0187$) naspram `shard-013` (`Bitmap Heap Scan`, $A_w/W = 0{,}670$): $d_{8D} = 1{,}338 \to d_{11D\text{-}BR_g} = 2{,}621$.
2. **Promjena selektivnosti filtera osnovnog skena (`event_filter_summary`, 4-bit `(0,0,0,1)`):** `shard-012` (`Seq Scan`, `0` odbačenih redova, $A_w/W = 0{,}0085$) naspram `shard-003` (`Seq Scan`, `950.037` odbačenih redova / 95% filtrirano, $A_w/W = 0{,}1693$ — 20× više pročitanih blokova po emitovanom redu); i `event_raw_wide_sample` (`l0`: 99,9% filtrirano, $A_w/W = 8{,}17$ vs `l3`: 0% filtrirano, $A_w/W = 0{,}0085$).
3. **Promjena širine FDW projekcije (`event_raw_wide_sample`, 4-bit `(0,0,0,1)`):** `shard-004` ($B/R_g = 67{,}9\text{ B/red}$) naspram `shard-009` ($B/R_g = 39{,}4\text{ B/red}$): $d_{8D} = 0{,}596 \to d_{11D\text{-}BR_g} = 1{,}443$.
4. **Skalno-zavisni JOIN omjer (`h1_physical:active_users`, `data_scale`):** pri rastu `250k → 4M` odnos podudaranja u `Hash Join` raste pa $J_{\mathrm{agg}}/W$ raste sa `0,395` na `0,752` ($d_{8D} = 0{,}431 \to d_{11D\text{-}BR_g} = 1{,}423$).

Ova dekompozicija direktno potvrđuje ključni metodološki zaključak: **pad `Sep`-a pri proširenju `8D → 11D` na starom `D1_dev` korpusu ne potiče od šuma na čistom skaliranju (`Sep = 19,23×`), nego od toga što je uža 4-bitna referentna oznaka u `P2` spojila izvršenja sa stvarno različitim pristupnim strategijama, selektivnošću skeniranja i širinom FDW redova.**

### 5.4. Arhivska revizija FDW koordinata `C/(K_f S_f)` i `R_f/C` (Korekcija #7)

- **Kasno GAC filtriranje (`R_f/C`):** u offline arhivi postoji `392` state-path zapisa s $R_f/C > 0$ (`386` u `corpus`, `6` u `h1_macro`, raspon `0,032`–`0,967`), a u live kampanji `L1–L3` tačno **`0`**. Međutim, u `D1_dev` nema nijednog kontrolisanog jednofaktorskog para za kasno GAC filtriranje: svih `929` parova sa $|\Delta(R_f/C)| \ge 0{,}05$ su ukršteni `cross_env_same_regime` `P2` parovi (npr. `shard-003` s `0,0323` vs `shard-012` s `0,9669`) koji su u staroj 4-bitnoj evaluaciji kažnjavali `G5_fdw` (zbog čega je `minus_G5_fdw` podizao `D1 Sep` sa `27,4×` na `84,4×`).
- **Veličina FDW dohvata (`C/(K_f S_f)`):** u arhivi postoji `50` kontrolisanih state-path parova (`36` u `formula`, `14` u `corpus`). Kod `28/50` parova ($C \gg S_{\mathrm{fetch}}$, npr. $C = 10^6$, $S_f: 100 \to 10.000$) broj dohvata $K_f$ se proporcionalno smanjuje pa je $C/(K_f S_f) \approx 0{,}99$ gotovo nepromijenjen. Kod `22/50` parova gdje $S_f$ prelazi $C$ (npr. `shard-004`, $C = 5.030$, $S_f: 100 \to 10.000$, $K_f: 51 \to 1$), $C/(K_f S_f)$ pada sa `0,986` na `0,503` ($d_{8D} = 1{,}22$ naspram $d_{8D \setminus G5} = 0{,}28$; `AUROC` aktivnih parova vs `P2_scale` iznosi `0,573` u `8D` naspram `0,081` bez `G5_fdw`).
- **Posljedica za Fazu 2:** pošto arhiva nema nijedan čist kontrolisani par za kasno GAC filtriranje ($R_f/C$) i ima samo parcijalno aktivan kontrast za $C/(K_f S_f)$, u zaključani protokol Faze 2 unaprijed se (prije pilota i snimanja) dodaju dva mala kontrolisana **FDW-G5 podbloka** (`D-filt` i `D-fetch`, po 1 familija × 4 stanja = +8 stanja / +24 mjerenja), strogo odvojena od osnovnog 48-stanjskog panela (`A, B, C, D`).
