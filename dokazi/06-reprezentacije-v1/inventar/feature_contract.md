# Ugovor fizičkih pokazatelja (Feature Contract)

Ovaj dokument definiše tačnu semantiku, izvore u `trace-document.json`, nazivnike i četverostupanjska pravila dostupnosti za sve kandidate izvornih mjera i izvedenih pokazatelja u kompozicionom okviru:

- **Jedinica analize:** jednoznačno identifikovana **regionalna izvršna putanja** $p \in P(e)$ (ne samo naziv regiona, jer jedan globalni upit može imati više FDW grana prema istom regionu), uz odvojeni **GAC omotač** $g(e)$ i eksplicitne pokazivače lokalnosti $\ell(p)$ (`region`, `max_worker_host`, `max_spill_host`).
- **Četverostupanjska semantika dostupnosti:** svaka mjera strogo razdvaja (1) **`observed`** (stvarna izmjerena nenegativna vrijednost, uklj. potvrđenu nulu `0`), (2) **`not_applicable`** (strukturno neprimjenjiv sloj/mehanizam, npr. `L`/`N_D_eff` bez repartitiona, `I_c`/`U_T` u višefaznim planovima, `B/C` pri ranom `LIMIT` prekidu `C_drained = false`), (3) **`undefined_zero_denominator`** (potvrđeno izmjerena nula u nazivniku, npr. `W = 0`, `R_g = 0` ili `C = 0` — nije izgubljen podatak nego matematički nedefinisan omjer), i (4) **`missing`** (stvarno nedostajuća ili nepotpuna telemetrija).
- **Zajednička pokrivenost kompletnog vektora `P_core`:** **8D** (`DRF`, `Tw/W`, `Tw_max/W`, `Tc/W`, `ISF_W`, `C/(K·S)`, `Rf/C`, `D_rep/W`): **`3923/3947` (99.39%)** potpuno opaženo, `8` `undefined_zero_denominator`, `16` `missing`; **9D** (`+ B/W`): **`3923/3947` (99.39%)**.
- **Vrijeme izvršavanja:** klijentsko trajanje (`gac_duration_ms`), trajanje `Foreign Scan` (`fdw_elapsed_ms`) i regionalno trajanje (`reg_elapsed_ms`) drže se **odvojeno kao vremenski kontekst** (za baseline `B0`, WAN ablacije i nezavisnu operativnu evaluaciju).
- **Topološka kompatibilnost naspram invarijantnosti:** sve regionalne mjere imaju fiksnu dimenziju nezavisno od broja workera $N_w \ge 2$ i permutacijski su invarijantne na preimenovanje workera, dok njihova *topološka invarijantnost* (`2 -> 6` workera, `3 -> 4` regiona) ostaje empirijska hipoteza za H1 i H3.

## 1. Katalog izvornih mjera i kandidata pokazatelja

| Oznaka | Naziv | Jedinica | Tačan izvor i formula | Pravilo nedostupnosti i napomena |
|---|---|---|---|---|
| `B` | FDW prijemni TCP bajtovi grane | B | fdw_network_observation.bytes_received (complete coverage, rescan=0) | not_applicable bez FDW; missing ako nedostaje mjerenje |
| `E` | Emitovani redovi Foreign Scan operatora | redovi | Actual Rows * Actual Loops na Foreign Scan | not_applicable bez FDW; missing ako nedostaje Actual Rows/Loops |
| `R_f` | Redovi odbačeni lokalnim filterom na GAC-u | redovi | Rows Removed by Filter * Actual Loops (0 samo bez Filter klauzule) | not_applicable bez FDW; missing ako postoji Filter bez brojača ili loops != 1 |
| `C` | Ukupno posjećeni FDW redovi (E + R_f) | redovi | E + R_f na jedno-prolaznom Foreign Scan (Actual Loops = 1) | not_applicable bez FDW; B/C zahtijeva i dokazan potpuni prolaz bez ranog LIMIT prekida |
| `B_over_W` | Relativni obim FDW prenosa (B / W) | B/red | B / W uz W > 0 (9. kandidat u H1a ablaciji) | not_applicable bez FDW; undefined_zero_denominator ako W = 0 |
| `B_over_C` | Gustoća FDW toka (B / C) | B/red | B / C uz C > 0 i dokazan potpuni prolaz (C_drained = true) | not_applicable bez FDW ili pri ranom LIMIT prekidu (C_drained=false); undefined_zero_denominator ako C = 0 |
| `fdw_visit_cap` | Iskorištenost FDW kapaciteta (C / (K * S)) | omjer | C / (fetch_batch_count * fetch_size) | not_applicable bez FDW; undefined_zero_denominator ako K*S = 0 |
| `fdw_local_rej` | Udio lokalnog odbacivanja na GAC-u (R_f / C) | [0,1] | R_f / C uz C > 0 | not_applicable bez FDW; undefined_zero_denominator ako C = 0 |
| `W` | Osnovne emisije skeniranja workera | redovi | Zbir Actual Rows * Actual Loops preko 7 baznih sken operatora s Relation Name (Actual Loops > 0) | missing ako worker plan nedostaje ili nije uparen |
| `R_g` | Izlazni redovi regionalnog koordinatora | redovi | Actual Rows * Actual Loops korijena regional_plan | missing ako regional_plan korijen nedostaje |
| `DRF` | Faktor redukcije podataka (W / R_g) | omjer | W / R_g uz R_g > 0 | undefined_zero_denominator ako R_g = 0 (nikad beskonačna redukcija niti missing) |
| `I_c` | Ulazni redovi regionalnog koordinatora s workera | redovi | Zbir emisija E(root_w,t) zatvorenih worker zadataka (direktna faza ili jednofazni citus_internal_stage_plan) | not_applicable kod repartitiona i višestrukih internih podplanova; missing kod nepotpunog zatvaranja |
| `T_c_bytes` | Ukupni privremeni upis korijena koordinatora | B | T_c_outer_bytes + T_c_internal_bytes (regional_plan + zasebni citus_internal_stage_plan korijeni) * block_size | missing ako brojač bloka nedostaje; 0 je stvarna izmjerena nula (čuvaju se i outer/internal zasebno) |
| `Tc_over_W` | Koordinatorov spill po baznoj emisiji (T_c / W) | B/red | T_c_bytes / W uz W > 0 (primarni kandidat u P_core) | undefined_zero_denominator ako W = 0; stabilan i pri malom/fiksnom R_g |
| `Tc_over_Ic` | Koordinatorov spill po stvarnom ulazu (T_c / I_c) | B/red | T_c_bytes / I_c uz I_c > 0 (uslovni Blok A) | not_applicable kod višefaznih planova; undefined_zero_denominator ako I_c = 0 |
| `Tr_over_Rg` | Koordinatorov spill po izlaznom redu (T_c / R_g) | B/red | T_c_bytes / R_g uz R_g > 0 (historijska kontrola za H1a) | undefined_zero_denominator ako R_g = 0; osjetljiv na fiksno R_g pri rastu skale |
| `T_w_bytes` | Zbir kumulativnih privremenih upisa workera | B | Sum_i Temp Written Blocks(root_w,i) * block_size | missing ako ijedan pripisani worker plan nema brojač |
| `Tw_over_W` | Zbirni worker spill po baznoj emisiji (T_w / W) | B/red | T_w_bytes / W uz W > 0 | undefined_zero_denominator ako W = 0 |
| `Tw_max_over_W` | Vršni lokalni worker spill (max_i T_w,i / W) | B/red | max_i (T_w,i) / W (permutacijski invarijantno; sigurno i pri W_i = 0 u repartition fazama) | undefined_zero_denominator ako W = 0; zamjenjuje nesigurno max_i(T_w,i/W_i) |
| `ISF_W` | Faktor neravnomjernosti osnovnih skenova workera | [0,1] | (N * max_i p_i - 1) / (N - 1) nad svim očekivanim workerima regiona | undefined_zero_denominator ako W = 0; topološki kompatibilan, ali topološka invarijantnost se testira |
| `U_T` | Jainov indeks ujednačenosti Citus zadataka | (0,1] | (sum x_t)^2 / (M * sum x_t^2) nad baznim emisijama zatvorenih zadataka (Blok A) | not_applicable kod višefaznog plana; undefined_zero_denominator ako W = 0 |
| `D_rep_bytes` | Materijalizovani bajtovi repartition razmjene | B | Zbir transfer_bytes repartition faze iz intermediate_result_graph (0 B pri potvrđenom odsustvu repartitiona) | razlikuje se od TCP bajtova na mreži; missing ako repartition postoji bez transfer_batch evidencije |
| `D_rep_over_W` | Relativni obim repartition razmjene (D_rep / W) | B/red | D_rep_bytes / W uz W > 0 (0 pri potvrđenom odsustvu repartitiona; 8. koordinata P_core) | undefined_zero_denominator ako W = 0; missing samo ako repartition postoji bez D_rep |
| `L` | Udaljeni udio repartition razmjene | [0,1] | D_remote / D_rep (source_node_id != target_node_id; uslovni Blok C) | not_applicable bez repartitiona; undefined_zero_denominator ako D_rep = 0 |
| `N_D_eff` | Efektivni broj odredišta repartition razmjene | >= 1 | 1 / sum_j p_j^2 po odredišnim čvorovima regiona (uslovni Blok C) | not_applicable bez repartitiona; zavisi od broja čvorova regiona |

## 2. Izmjerena dostupnost po kampanjama (% opaženih putanja)

Sve kampanje (uključujući jednoregionalne `mixture` i `diff_loc`) izvršene su kroz GAC/FDW sloj, pa su `B`, `B_over_W` i `fdw_visit_cap` mjerljivi svugdje; kod `B_over_C` vrijednost je `not_applicable` na `LIMIT`/top-k upitima bez dokazanog potpunog prolaza (`C_drained = false`). Za `L` prikazan je broj opaženih u odnosu na putanje sa stvarno opaženim repartitionom (`op./rep.`).

| Kampanja | Putanje | `P_core 8D/9D` | `DRF` | `Tw_over_W` | `Tw_max_over_W` | `Tc_over_W` | `D_rep_over_W` | `B_over_W` | `ISF_W` | `Tc_over_Ic` | `U_T` | `B_over_C` | `L` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `corpus` | 2080 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 92% | 92% | 50% | 148/148 |
| `diff_loc` | 40 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0/0 |
| `formula` | 216 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0/0 |
| `h1_macro` | 68 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0/0 |
| `h1_physical` | 216 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0/0 |
| `h3_panel` | 210 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 67% | 67% | 100% | 70/70 |
| `logistika` | 108 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0/0 |
| `mixture` | 240 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 57% | 57% | 100% | 0/0 |
| `regime_sig_blind` | 288 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 0% | 0/0 |
| `topology` | 481 | 97% | 97% | 97% | 97% | 97% | 97% | 97% | 97% | 92% | 92% | 100% | 23/23 |

## 3. Revizija izvora `block_size` i verzija šeme kolektora

- **Verzije šeme `trace-document`:** `citracer-trace-document-v5`: 1962
- **Izvor veličine bloka (`block_size`) po putanjama:** `backend`: 3839, `node_snapshot`: 108
- **Napomena o `work_mem` na kampanji `logistika`:** u svih 54 snimka `target_backends` je zabilježio `'0'` (što PostgreSQL ne dopušta, pa je označeno kao nedostajuće u `execution_inventory.csv`), dok stvarna klaster konfiguracija u `local/logistika-prenos-r2/guc.json` iznosi `64MB` (`65536` KiB).
- **GAC omotač (`g(e)`):** u svim globalnim (FDW) kampanjama `gac_temp_bytes`, `gac_output_rows`, `fdw_total_bytes` i `gac_spill_present` čuvaju se odvojeno u `execution_inventory.csv` kako se GAC režim ne bi miješao s regionalnim putanjama.
