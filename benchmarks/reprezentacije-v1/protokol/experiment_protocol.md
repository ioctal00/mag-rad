# Protokol ujedinjenih eksperimenata H4 → H1 → H2 → H3 (`v1.0-frozen`)

> **STATUS: `v1.0-frozen` — ZAMRZNUT PROTOKOL (Faza 1).**
> Integritet protokola zaključan je u `PROTOCOL_SHA256SUMS`. Sve implementacijske pojedinosti (skaliranje, prazni klasteri, seedovi, poravnanje putanja i težine familija) zaključane su u [implementation_manifest.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/protokol/implementation_manifest.md). Cloud infrastruktura se ne pokreće prije završetka Faza 2–3 i zamrzavanja modela.

---

## 1. Petofazni tok (strogo razdvajanje `Protocol Freeze` od `Model Freeze`)

1. **Faza 1 — `Protocol Freeze` (`v1.0-frozen`):** zaključavanje definicija režima, pokazatelja, metrika, podjele podataka, implementacijskih pravila i live manifesta uz SHA-256 kontrolne sume (`PROTOCOL_SHA256SUMS`).
2. **Faza 2 — Regresijska provjera + Offline razvoj na `D1_dev`:**
   - Prvo prolazak automatske regresijske kapije (`verify_inventory_regression.py` — `T_c` disjunktnost/sabiranje, jedinstvenost unutrašnjih podplanova, `Actual Loops > 0`, particija razmjene, `ISF_W = W_spread_abs / A_W`).
   - Zatim ugniježđena grupisana unakrsna validacija po `semantic_sql_family` nad `D1_dev` (H1a-1, H1a-2, H1b, H2 `2×2` ablacija, H3b retrospektivni LOCO).
3. **Faza 3 — `Model Freeze` (`model_freeze.json` + SHA-256):**
   - Treniranje konačnih modela (`KM-hard`, `KM-soft`, `FCM-hard`, `FCM-soft` za $K \in \{2,4,6,8,12,16\}$) isključivo na `D1_dev` po unaprijed zaključanom pravilu izbora reprezentacije/skaliranja.
   - Zaključavanje **brojčanih margina prihvatljivog pada za H3** isključivo na osnovu `D1_dev` vanjske CV (u zaključanom dodatku `model_freeze.json`) — **strogo PRIJE otvaranja `D2_retro_*` rezultata!**
4. **Faza 4 — Retrospektivni H3 (`D2_retro_*`):**
   - Primjena potpuno zamrznutih modela iz Faze 3 na `D2_retro_param`, `D2_retro_panel`, `D2_retro_topo` i `D2_retro_log` bez ikakvog podešavanja modela ili pragova. *(I dalje nosi status retrospektivnih dokaza zbog ranijeg uvida u arhivu.)*
5. **Faza 5 — Prospektivni potvrđujući live paneli (`L1–L3`):**
   - Odvojeni tehnički pilot + izvršenje 324 mjerenja prema [live_manifest.md](file:///home/mirna/citracer-thesis/benchmarks/reprezentacije-v1/protokol/live_manifest.md), uz primjenu istog zamrznutog `model_freeze.json`.

---

## 2. Profili reprezentacija (`P_core` 8D primarno + 7D/9D ablacije + `P_ext`)

### 2.1. `P_core` kandidati (zajednička pokrivenost `3.923 / 3.947 = 99,39%`)

| # | Pokazatelj | Transformacija | Fizička dimenzija | Uloga |
|---:|---|---|---|---|
| 1 | `DRF` | $\log(1 + W / R_g)$ | Regionalna redukcija | `P_core` (7D / 8D / 9D) |
| 2 | `Tw_over_W` | $\log(1 + T_w / W)$ | Zbirni worker spill $[\mathrm{B/red}]$ | `P_core` (7D / 8D / 9D) |
| 3 | `Tw_max_over_W` | $\log(1 + \max_i T_{w,i} / W)$ | Najveći pojedinačni worker spill u odnosu na regionalni rad $W$ | `P_core` (7D / 8D / 9D) |
| 4 | `Tc_over_W` | $\log(1 + T_c / W)$ | Koordinatorov spill po baznoj emisiji (`Tc/Rg` kontrola u H1a) | `P_core` (7D / 8D / 9D) |
| 5 | `ISF_W` | $\mathrm{ISF}_W \in [0, 1]$ | Neravnomjernost baznih sken emisija | `P_core` (7D / 8D / 9D) |
| 6 | `fdw_visit_cap` | $C / (K_{\mathrm{fetch}}\cdot S)$ | Iskorištenost FDW dohvata | `P_core` (7D / 8D / 9D) |
| 7 | `fdw_local_rej` | $R_f / C \in [0, 1]$ | Lokalno odbacivanje na GAC-u | `P_core` (7D / 8D / 9D) |
| 8 | `D_rep_over_W` | $\log(1 + D_{\mathrm{rep}} / W)$ | Relativni obim materijalizovanog repartitiona ($0$ pri odsustvu) | **Primarni `P_core` (8D)**; izostavljen u 7D |
| 9 | `B_over_W` | $\log(1 + B / W)$ | Relativni obim FDW TCP bajtova | **Unaprijed definisana 9D ablacija u H1** |

- Preostalih `24 / 3.947` putanja: `16` (`0,41%`) `missing` (nepotpuni `topology` tragovi) i `8` (`0,20%`) `undefined_zero_denominator` ($W = R_g = C = 0$).
- **Uslovni blokovi (`P_ext`, evaluirani stratifikovano na svojoj domeni bez nuliranja `not_applicable`):** Blok A (`Tc_over_Ic`, `U_T` na `90,7%` jednofaznih putanja), Blok B (`B_over_C` na `66,5%` `C_drained=true` putanja), Blok C (`L`, `N_D_eff` na `241/241` repartition putanja). Odvojeni GAC omotač $g(e)$ evaluira se isključivo na nivou izvršenja $e$.

---

## 3. H1 dizajn — zadatak E1 (Invarijantnost i diskriminativnost)

### 3.1. `H1a-1` (strogo kontrolisana normalizacija nad identičnim fizičkim izvorima)

Apsolutna (`B1_match`), log-apsolutna (`B2_match`), relativna (`B3_match`) i kombinovana (`B4_match`) reprezentacija koriste **potpuno identične fizičke operande** (uključujući i normalizacijski nazivnik ISF-a $A_W = (N_w - 1)W / N_w$!):

| Fizički izvorni operandi (`B1_match` / `B2_match`) | Relativni parnjak (`B3_match`) |
|---|---|
| $W,\; R_g$ | $\log(1 + W/R_g)$ |
| $T_w,\; W$ | $\log(1 + T_w/W)$ |
| $\max_i T_{w,i},\; W$ | $\log(1 + \max_i T_{w,i}/W)$ |
| $T_c,\; W$ | $\log(1 + T_c/W)$ |
| $W_{\mathrm{spread,abs}},\; A_W = (N_w - 1)\frac{W}{N_w}$ | $\mathrm{ISF}_W = W_{\mathrm{spread,abs}} / A_W$ |
| $C,\; K_{\mathrm{fetch}}\cdot S$ | $C / (K_{\mathrm{fetch}}\cdot S)$ |
| $R_f,\; C$ | $R_f / C$ |
| $D_{\mathrm{rep}},\; W$ | $\log(1 + D_{\mathrm{rep}}/W)$ |
| *(u 9D varijanti)* $B,\; W$ | $\log(1 + B/W)$ |

### 3.2. `H1a-2` (ukupni profili) i formalizovani `H1b` (globalni opseg vs regionalna putanja)

- **`H1a-2`:** `B0` (vremensko-mrežni baseline), `B1_match–B4_match`, `P_core 7D / 8D / 9D`, poređenje `Tc/W` vs `Tc/Rg` vs `Tc/Ic`, i uslovni `P_ext` blokovi A/B/C.
- **`H1b` — tačna funkcija globalne agregacije:** za svako globalno izvršenje $e$ konstruišemo dva globalna baseline vektora i emitujemo ih na svaku putanju $p \in P(e)$ radi direktnog poređenja sa $b(p)$ nad istim putanjskim ciljevima $y_{\mathrm{core}}(p)$ i istim parovima:
  1. **`G_sum` (fizički sabrani globalni profil):** omjeri izračunati iz zbirova sirovih operanada preko svih putanja $p \in P(e)$: $W_{\mathrm{glob}} = \sum_p W_p$, $R_{\mathrm{glob}} = \sum_p R_{g,p}$, $T_{w,\mathrm{glob}} = \sum_p T_{w,p}$, $T_{w,\max,\mathrm{glob}} = \max_p \max_i T_{w,p,i}$, $T_{c,\mathrm{glob}} = \sum_p T_{c,p}$, $D_{\mathrm{rep,glob}} = \sum_p D_{\mathrm{rep},p}$, $B_{\mathrm{glob}} = \sum_p B_p$, $C_{\mathrm{glob}} = \sum_p C_p$, $R_{f,\mathrm{glob}} = \sum_p R_{f,p}$, $(K\cdot S)_{\mathrm{glob}} = \sum_p K_p S_p$, te globalni $\mathrm{ISF}_{W,\mathrm{glob}}$ nad skupom svih workera klastera (ili regionalni prosjek gdje pojedini hostovi nisu spojeni).
  2. **`G_mean` (kontrola prosjeka putanja):** aritmetička sredina $\bar{b}(e) = \frac{1}{|P(e)|}\sum_{p\in P(e)} b(p)$.

### 3.3. Referentni kriterij sličnosti i primarno poređenje **`P2 vs P3`**

- **Primarni E1 referentni kriterij (bez cirkularnosti):** **strukturna sličnost** definisana kao tačna jednakost 4-bitnog jezgra $y_{\mathrm{core}}(p) = (\texttt{regional\_agg}, \texttt{repartition}, \texttt{worker\_spill}, \texttt{regional\_spill})$ (uz eksplicitnu dopunsku 5-bitnu provjeru s `high_skew: ISF_W >= 0,35` i zasebnu analizu `broadcast` / `worker_join`).
- **Sekundarni E1:** odvojena kvantitativna analiza promjena pojedinačnih fizičkih intenziteta (bez uvođenja proizvoljnog globalnog praga koji bi definisao „isti intenzitet“).
- **Četiri kategorije parova (`P1–P4`) i centralni kontrast:**
  - **`P1`:** isti $y_{\mathrm{core}}$, isto okruženje (ponavljanja),
  - **`P2`:** isti $y_{\mathrm{core}}$, različito okruženje (skala, WAN, `fetch_size`, topologija `2→6`/`3→4`),
  - **`P3`:** različit $y_{\mathrm{core}}$, isto okruženje (promjena mehanizma),
  - **`P4`:** različit $y_{\mathrm{core}}$, različito okruženje (zajednička robusnost).
  - **Centralna primarna metrika H1:** **AUROC udaljenosti za `P2 vs P3`** (ravnopravno ponderisano po semantičkim SQL familijama), jer `P1` ponavljanja mogu vještački napuhati zbirni AUROC! Uz to se obavezno prikazuju `P2 vs P4`, `{P1,P2} vs {P3,P4}`, kontrolisani tripleti `(a, p+ ∈ P2, p- ∈ P3)`, i `Sep` samo kao dopunska metrika.
- **Permutacijska provjera i `diff_loc`:** čista permutacija provjerava se determinističkim preimenovanjem workera na postojećim snimcima (`max |diff| = 0` po konstrukciji). Stvarni parovi iz `diff_loc` i `h3_panel` (`EU 50/50 → 90/10`) klasifikuju se isključivo po stvarnom opaženom ishodu $(S, Q, \ell)$ — nikad automatski kao čista permutacija.

---

## 4. H2 dizajn — zadatak E2 (`2 × 2` ablacija i jedan primarni kriterij)

- **Četiri metode nad istom H1 reprezentacijom:** `KM-hard`, `KM-soft`, `FCM-hard`, `FCM-soft` (sa **identičnom** FCM formulom pripadnosti $u_k(z)$ i **identičnim** trening-profilom prototipova $q_k$, izračunatim iz dominantnih trening-članova bez dodatnog nadziranog ridge učenja!).
- **Hiperparametri:** $K \in \{2, 4, 6, 8, 12, 16\}$; **$m = 2{,}0$ primarno**, $m \in \{1{,}5,\; 2{,}5\}$ kao provjera osjetljivosti.
- **Jedan zaključani primarni kriterij H2:** prosječni makro Brier score nad 4 glavne strukturne osobine $y_{\mathrm{core}}$ **na mješovitim režimima** ($\sum_j y_{\mathrm{core},j}(p) \ge 2$), prosječen preko kompaktnog kataloga $K \in \{2, 4, 6\}$:
  $$\Delta_{\mathrm{H2}} = \frac{1}{3} \sum_{K \in \{2, 4, 6\}} \left(\mathrm{BS}_{\mathrm{FCM\text{-}soft},K}^{\mathrm{mixed}} - \mathrm{BS}_{\mathrm{KM\text{-}hard},K}^{\mathrm{mixed}}\right) \qquad (\text{niže je bolje}),$$
  uz direktnu dekompoziciju: efekat mekog dekodiranja ($\mathrm{BS}_{\mathrm{KM\text{-}soft}} - \mathrm{BS}_{\mathrm{KM\text{-}hard}}$) i efekat FCM centara ($\mathrm{BS}_{\mathrm{FCM\text{-}soft}} - \mathrm{BS}_{\mathrm{KM\text{-}soft}}$).
- **Sekundarne analize H2:** Brier score na svim putanjama, `exact match` kompletnih 4-bitnih kombinacija, numerički `MAE` profila $Q(p)$ (uz napomenu da suprotni smjerovi Brier vs MAE nisu kontradikcija nego empirijski kompromis semantičke i numeričke vjernosti!), cijela kriva $K \in \{2,4,6,8,12,16\}$, kros-$K$ poređenje (`soft` pri malom $K$ vs `hard` pri $K'=12,16$), *center shrinkage* dijagnostika, te očuvanje E1 sličnosti mjereno isključivo u **zajedničkom dekodiranom semantičkom prostoru $\hat{y}(x)$** (ne na sirovim simpleks vs one-hot udaljenostima!).
- **Razdvajanje kompresije od posrednog dekodiranja:** `worker_spill`, `regional_spill` i `repartition` (u `8D` s `D_rep/W`) označeni su kao **vjernost kompresije poznate informacije**; `repartition` (u `7D` bez `D_rep/W`) i `worker_join` kao **posredno strukturno dekodiranje**.

---

## 5. H3b kompozicionalna generalizacija i analitička granica konveksnog dekodera

### 5.1. Teorijsko ograničenje konveksnog semantičkog dekodera (obavezno u protokolu!)

Ako u trening skupu nikada nije prisutna istovremena pojava dva mehanizma $A$ i $B$ (npr. `repartition` $y_R$ i `regional_agg` $y_A$ u `D1_dev`, gdje je za svaki trening uzorak $y_R + y_A \le 1$), onda za prosječni semantički profil svakog prototipa važi $q_{k,R} + q_{k,A} \le 1$, pa za **svaku konveksnu kombinaciju** $\hat{y} = \sum_{k=1}^{K} u_k q_k$ ($u \in \Delta^{K-1}$) nužno slijedi:
$$\hat{y}_R + \hat{y}_A \le 1.$$
Za stvarnu neviđenu kombinaciju $(y_R, y_A) = (1, 1)$, minimalni teorijski mogući prosječni Brier score na te dvije oznake za bilo koji konveksni dekoder iznosi **$\mathbf{0{,}25}$** (postiže se pri $\hat{y} = (0{,}5;\; 0{,}5)$, u poređenju s **$0{,}50$** za tvrdi prototip $(1, 0)$).

### 5.2. Analitička donja granica greške $E_{\min}(y)$ i dekompozicija H3b greške

Za svaku ciljanu neviđenu kombinaciju $y \in \{0,1\}^d$ i naučeni katalog semantičkih profila $Q_{\mathrm{train}} = \{q_1, \dots, q_K\}$ računamo egzaktnu analitičku donju granicu konveksnog omotača (konveksni kvadratni program na simpleksu $\Delta^{K-1}$):
$$E_{\min}(y;\, Q_{\mathrm{train}}) = \min_{v \in \Delta^{K-1}} \frac{1}{d} \left\| y - \sum_{k=1}^{K} v_k q_k \right\|_2^2.$$
Time se ukupna greška na neviđenoj kombinaciji egzaktno razlaže na:
1. **$E_{\min}(y;\, Q_{\mathrm{train}})$ — ograničenje kataloga i konveksnog dekodera** (strukturna donja granica koju nijedna dodjela pripadnosti ne može probiti),
2. **$\mathrm{BS}(y, \hat{y}) - E_{\min}(y;\, Q_{\mathrm{train}})$ — stvarna greška centara i dodjele pripadnosti** (koliko se stvarni `FCM-soft` / `KM-soft` približavaju teorijskoj granici, te u poređenju s direktnim fizičkim profilom `P_core` kao referencom bez prototipske kompresije).

### 5.3. Dva strogo razdvojena LOCO režima u retrospektivnom H3b

Nad 4 dobro podržane više-mehanizamske ćelije u `D1_dev` (`(0,1,1,1)`, `(0,0,1,1)`, `(0,1,0,1)`, `(0,1,1,0)`) **uvijek odvojeno izvještavamo**:
1. **`LOCO-within-family`:** iz treninga je uklonjena samo ciljna kombinacija $c^*$, dok ostale kombinacije istih SQL familija ostaju u treningu.
2. **`LOCO-unseen-family` (strožiji test):** iz treninga su uklonjene i ciljna kombinacija $c^*$ **i sve ostale putanje testnih SQL familija** (grupirani vanjski fold po semantičkoj SQL familiji + uklonjena kombinacija $c^*$ iz preostalih familija!).

---

## 6. Unaprijed definisani kriteriji ishoda hipoteza (H1–H3)

| Hipoteza | Primarni test | Kriterij potvrde / odbacivanja |
|---|---|---|
| **H1** | Uparena razlika **AUROC (`P2 vs P3`)** između `B3_match` i `B2_match`/`B1_match` (`H1a-1`) te `P_core` vs `G_sum` (`H1b`), ravnopravno po semantičkim SQL familijama | Potvrđena ako je $\Delta\mathrm{AUROC} > 0$ uz 95% blok-bootstrap CI po familijama strogo $> 0$ (i bez kolapsa na `P3`/`P4`). Ako CI obuhvata 0 → *neodlučivo / nepotvrđeno*. |
| **H2** | $\Delta_{\mathrm{H2}} = \frac{1}{3}\sum_{K \in \{2,4,6\}} (\mathrm{BS}_{\mathrm{FCM\text{-}soft},K}^{\mathrm{mixed}} - \mathrm{BS}_{\mathrm{KM\text{-}hard},K}^{\mathrm{mixed}})$ | Potvrđena ako je $\Delta_{\mathrm{H2}} < 0$ s 95% CI po familijama strogo $< 0$, uz eksplicitnu dekompoziciju `KM-soft` (efekat dekodiranja) vs `FCM-soft` (efekat centara). Ako je $\Delta_{\mathrm{H2}} \ge 0$ ili CI obuhvata 0 → H2 se otvoreno proglašava nepotvrđenom/odbačenom. |
| **H3** | Zamrznuti `model_freeze.json` primijenjen na `D2_retro_*` (Faza 4) i `L1–L2` (Faza 5), odvojeno za **H3a** (poznati režimi) i **H3b** (neviđene kombinacije uz $E_{\min}$) | Dvostruki uslov: (a) bolji od prevalencijskog baselinea za zaključanu marginu **I** (b) pad kvaliteta $\Delta_{\mathrm{transfer}}$ unutar margine zaključane u `model_freeze.json` isključivo na osnovu `D1_dev` vanjske CV (nikad na osnovu `D2`!). Ako CI prelazi prag → *neodlučivo*. *(L3 je dopunska operativna studija, ne obavezan kriterij potvrde H3.)* |
