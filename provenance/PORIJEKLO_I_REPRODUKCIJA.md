# Porijeklo, specifikacija protokola i reprodukcija eksperimenata

Ovaj dokument objedinjuje repozitorijsku, revizijsku i reprodukcionu
dokumentaciju za magistarski rad i verifikovane dokazne pakete u direktoriju
[`dokazi/`](../dokazi/). Namijenjen je recenzentima, komisiji i čitaocima koji
žele povezati opisne nazive iz rada s internim kodovima tabela i datoteka,
provjeriti `SHA-256` kontrolne sume fiksiranih modela i protokola, pregledati
sekundarne kontrole osjetljivosti te reprodukovati analize na Nivou 1 ili
Nivou 2.

Za brzi pregled punih SQL tekstova svih analiziranih upita i njihovih ključeva
dostupan je katalog [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md),
zbirna mapa poglavlja nalazi se u [`README-paket-provjere.md`](README-paket-provjere.md),
a manifest revidiranih H1 parova, proračuna za H2 i H3 te uparenog mjerenja
troška od 29. 11. 2026. nalazi se u
[`dokazi/08-revizija/README.md`](../dokazi/08-revizija/README.md).

---

## 1. Rječnik opisnih naziva iz rada i internih kodova paketa

Radi čitljivosti glavnog teksta (Poglavlja 5 do 10), interni kodovi skupova,
modela i datoteka iz dokaznih paketa [`dokazi/05-h3-ponavljanje/`](../dokazi/05-h3-ponavljanje/),
[`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/) i
[`dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/) u prozi su zamijenjeni
opisnim nazivima. Sljedeća tabela daje potpunu vezu jedan na jedan.

| Naziv u glavnom tekstu | Kod u dokaznim paketima | Tačan opseg i uloga |
| --- | --- | --- |
| Razvojni arhivski skup | `D1_dev` | 1.180 jedinstvenih regionalnih putanja (strog presjek), 20 SQL familija. |
| Retrospektivni arhivski skupovi | `D2_retro_*` | 739 putanja: topologija (233), H3 panel (42), parametarski (144), mješoviti (240), lokacija (8) i stara logistika (72). |
| Novi skup osnovne sheme | `L1` (`L1a` do `L1d`) | 60 prospektivnih izvršenja (36 ranije neispitanih kombinacija i 24 kontrole). |
| Vanjska logistička shema | `L2` (`L2a` do `L2d`) | 144 prospektivna izvršenja (8 familija: repartition, privremeni upis, neravnomjernost, skala i mreža). |
| Memorijska studija `work_mem` | `L3` (`M1` do `M4`) | 120 izvršenja kroz obje sheme (8 krivih: 6 za workere i 2 za koordinator). |
| Završna kampanja bez privremenog upisa | `Faza 2` (`A` do `D`, `DF1` i `DF2`) | 168 izvršenja (56 stanja, 504 putanje, nula privremenih upisa, 14 SQL familija). |
| Izvorna i z-standardizovana verzija | `v1.0-frozen`, `v1.1-zscore` | Robusno skaliranje (`median_iqr`) naspram z-standardizacije (`zscore`). |
| Vrijeme, sirovi, log-aps. i relativni | `B0`, `B1`, `B2`, `B3` (`P_core`) | Četiri reprezentacije u H1 (uz spojeni `B4` te proširene `11D-BRg` i `11D-BW`). |
| Dva uslova prenosa (H3) | `Pravilo A`, `Pravilo B` | Smanjenje greške $\le 0{,}60\times$ polazne procjene i granica $\le$ `dev_OOF + 0,080` (razvojna unakrsna greška). |
| Udio tačnih parova i bliži par | `AUROC`, `triplets` | Formalna oznaka poretka parova i prateća mjera trojki u H1 protokolu. |
| Srednja kvadratna greška (MSE) | `Brier score` | Kvadratna greška nad binarnim osobinama plana u H2 i H3 protokolu. |
| Matrice $M \times N$ i $M_1 \times M_2$ | `manifest_blocks.csv` | Objedinjena $2 \times 2$ sinteza bez ponovnog učenja uz spisak fizički isključenih ćelija (`excluded_cells.csv`). |
| Tekući primjer `LQ1` (H1 do H3) | `L2a`, `L2d` (`LQ1`) | Isti vanjski logistički SQL upit praćen od sirovih operanada kroz H1 ($4\times$ skala, 40 ms WAN), H2 (`skew` i `worker_spill`) te H3 (stabilna oznaka C2). |

---

## 2. Specifikacija fiksiranih modela i kriptografske sume (`SHA-256`)

Svi parametri pripreme podataka, hiperparametri grupisanja, pojedinačni pragovi
degradacije (`Pravilo B`: `dev_OOF + 0,080`) i kriptografske sume
fiksiranih protokola i modela u paketima
[`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/) i
[`dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/) sažeti su u nastavku.

### 2.1 Parametri pripreme, hiperparametri i pragovi degradacije (`v1.0-frozen` i `v1.1-zscore`)

| Stavka protokola | Izvorna verzija `v1.0-frozen` | Z-standardizovana verzija `v1.1-zscore` |
| --- | --- | --- |
| Ulazni profil ($P_{\mathrm{core}}$) | Osam relativnih pokazatelja po regionalnoj putanji (`DRF`, `T_w/W`, `T_{w,max}/W`, `T_c/W` uz prošireni $T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$, `ISF_W`, `C/(K_f S_f)`, `R_f/C` i `D_rep/W`), uz ablacije `7D` (bez `D_rep/W`) i `9D` (uz `B/W`). | Identično kao u `v1.0-frozen`. |
| Transformacija i standardizacija | $\ln(1 + x)$ na šest koordinata profila (sve osim `ISF_W` i `R_f/C`), zatim `median_iqr`: kada je $\mathrm{IQR} < 10^{-12}$ prelazi na standardnu devijaciju ($\sigma \ge 10^{-12}$), a pri nultoj varijaciji koordinata se preslikava u `0` i na vanjskom testu (isključivo sa skupa za učenje `D1_dev`). | Identične ulazne koordinate i $\ln(1 + x)$, zatim `zscore` standardizacija ($\sigma \ge 10^{-12}$, a pri nultoj varijaciji koordinata se preslikava u `0` i na vanjskom testu), isključivo sa skupa za učenje `D1_dev`. |
| Algoritmi, mreža i CI | K-means (`k-means++`, Lloyd) i FCM ($m \in \lbrace 1{,}5,\; 2{,}0,\; 2{,}5 \rbrace$, primarno $m = 2{,}0$), 10 sjemena, najviše 300 iteracija (`max_iter = 300`), tolerancija $10^{-7}$, mreža $K \in \lbrace 2, 4, 6, 8, 12, 16 \rbrace$, četiri varijante rekonstrukcije (`KM-h`, `KM-s`, `FCM-h`, `FCM-s`) i porodični blok-bootstrap (2.000 uzorkovanja sa zamjenom za 95% CI). | Identično kao u `v1.0-frozen`. |
| Pragovi degradacije ($K = 6$, `Pravilo B`: `dev_OOF + 0,080`) | `KM-h` $\le 0{,}1652$, `KM-s` $\le 0{,}1649$, `FCM-h` $\le 0{,}1583$, `FCM-s` $\le 0{,}1640$ | `KM-h` $\le 0{,}1145$, `KM-s` $\le 0{,}1246$, `FCM-h` $\le 0{,}1206$, `FCM-s` $\le 0{,}1305$ |
| Pragovi degradacije ($K = 12$, `Pravilo B`: `dev_OOF + 0,080`) | `KM-h` $\le 0{,}1678$, `KM-s` $\le 0{,}1578$, `FCM-h` $\le 0{,}1622$, `FCM-s` $\le 0{,}1523$ | `KM-h` $\le 0{,}1157$, `KM-s` $\le 0{,}1255$, `FCM-h` $\le 0{,}1196$, `FCM-s` $\le 0{,}1284$ |

### 2.2 Puni kriptografski `SHA-256` potpisi fiksiranih modela i protokola

| Paket i verzija | Datoteka | Puni `SHA-256` potpis |
| --- | --- | --- |
| `06-reprezentacije-v1` (`v1.0-frozen`) | `modeli/model_freeze.json` | `794a11469aaf484b62fa3f1addc342723a07fc46bfaeae53cd2862727482fc5f` |
| `06-reprezentacije-v1` (`v1.0-frozen`) | `modeli/MODEL_FREEZE.sha256` | `308dbed32edd50d4d129f438cebc2db4bea17a15dd7ff674077b0ecec0a26656` |
| `06-reprezentacije-v1` (`v1.0-frozen`) | `protokol/PROTOCOL_SHA256SUMS` | `73c67449284588146c14d0aa36f1402d79683593cf7a81f696af2b0c1df6a7cf` |
| `06-reprezentacije-v1` (`v1.1-zscore`) | `modeli/model_freeze_v1_1_zscore.json` | `4863ffc6412ee880c5a9a596d53e643ef49b5099543ccba7013a115bdbf5e0fa` |
| `06-reprezentacije-v1` (`v1.1-zscore`) | `modeli/MODEL_FREEZE_V1_1.sha256` | `e786d8ab27830120376759e19528cb2647da79e6a17a35b8b1683ddb1e9c3355` |
| `06-reprezentacije-v1` (`v1.1-zscore`) | `protokol/protocol_v1_1_addendum.md` | `b5dbbb02e91182b5ecc42292f23ee45439717def33a3268869a10433d645cfb5` |
| `06-reprezentacije-v1` (`v1.1-zscore`) | `protokol/PROTOCOL_V1_1_SHA256SUMS` | `26b127f03757165b049d282a6bf7f145b3d5e76c7676b36a7f0b58c0355a3c8f` |
| `06-reprezentacije-v1` (`K=6` prototipovi) | `modeli/learned_prototypes_k6.json` | `6a59734d2a3cb76571c219a92314b5f1645457a4dd5561803822fe27ebb7b131` |
| `07-faza2-obuhvat` (`v2.0-frozen`) | `protokol/PROTOKOL_FAZA2_SPILL_FREE_TPCH.md` | `fa5606e6611e7b3ac9af69e1aef28633b0a5198c74f5a502d22b8dde987b6419` |
| `07-faza2-obuhvat` (`v2.0-frozen`) | `protokol/faza2_scalers_freeze.json` | `759e8b90b88b414025306caa4def3f1a29d9bb461e236e26074614068eda65a4` |
| `07-faza2-obuhvat` (`v2.0-frozen`) | `protokol/FAZA2_PROTOCOL_SHA256SUMS` | `367ddccaf674bcb94d98699198d609e8e32fe51f0036a622309b8acf8450eb5a` |

Napomena o Fazi 2 (`v2.0-frozen`): svi parametri standardizacije u datoteci
`faza2_scalers_freeze.json` fiksirani su isključivo na razvojnom skupu `D1_dev`
($n = 1.180$), dok su postojeći `8D` prototipovi iz
`model_freeze_v1_1_zscore.json` preuzeti bez ponovnog učenja (nijedan `11D`
model grupisanja nije učen).

---

## 3. Uslovni pokazatelji izvan osnovnog 8D i 11D profila

Sljedeći pokazatelji aktiviraju se isključivo na planovima s valjanim nazivnikom
(bez zamjene nedefinisanih vrijednosti nulom) i dopunjuju osnovni kompozicioni
profil $P_{\mathrm{core}}$ (`8D`) te prošireni kandidat (`11D`):

1. **Gustina FDW toka ($d_{\mathrm{FDW}}$):**

   $$d_{\mathrm{FDW}} = \frac{B}{C}$$

   Primjenjuje se na grane bez ranog prekida pod klauzulom `LIMIT`. Kada vrijedi
   $C = R_g$, gustina prelazi u omjer FDW bajtova i regionalnog izlaza, što u
   proširenom `11D-BRg` profilu ulazi direktno kao koordinata širine FDW
   projekcije.

2. **Intenzitet koordinatorovog privremenog upisa ($j_c$):**

   $$j_c = \frac{T_c}{I_c}$$

   Definisan je na jednofaznim planovima s nenultim ulazom na regionalni
   koordinator ($I_c > 0$).

3. **Udaljeni udio repartition razmjene ($L$):**

   $$L = \frac{\sum_{i \neq j} D_{ij}}{D_\Sigma} \in [0, 1], \qquad D_\Sigma = \sum_{i,j} D_{ij}$$

   Ovdje $D_{ij}$ označava obim međurezultata prenesen s čvora $i$ na čvor $j$.
   Vrijednost $L = 0$ označava čisto lokalno čitanje bez prenosa među čvorovima.

4. **Efektivni broj odredišta razmjene ($N_{D,\mathrm{eff}}$):**

   $$N_{D,\mathrm{eff}} = \frac{1}{\sum_j p_j^2} \ge 1, \qquad p_j = \frac{\sum_i D_{ij}}{D_\Sigma}$$

   Pokazatelj mjeri na koliko odredišnih čvorova je razmjena efektivno
   raspoređena.

5. **Jainov indeks ravnomjernosti zadataka ($U_T$):**

   $$U_T = \frac{\left(\sum_{t=1}^{M} a_t\right)^2}{M \sum_{t=1}^{M} a_t^2} = \frac{1}{M \sum_{t=1}^{M} p_t^2} = \frac{M_{\mathrm{eff}}}{M} \in \left[\frac{1}{M}, 1\right], \qquad p_t = \frac{a_t}{\sum_{s=1}^{M} a_s}, \qquad M_{\mathrm{eff}} = \frac{1}{\sum_{t=1}^{M} p_t^2}$$

   Ovdje su $a_t$ količine rada po zadatku, $p_t$ njihovi udjeli, a $M$ ukupan
   broj zadataka. Skala je obrnuta od $\mathrm{ISF}_N$ ($U_T = 1$ označava
   potpuno ravnomjerne zadatke), a indeks ostaje invarijantan na ravnomjerno
   usitnjavanje zadataka.

---

## 4. Potpuni rezultati sekundarnih kontrola osjetljivosti

Ovaj odjeljak čuva sve sekundarne numeričke kontrole iz Poglavlja 7 do 10
(H1, H2, H3 i L3) te završne kampanje bez privremenog upisa (`Faza 2`).

### 4.1 H1: `median_iqr`, mjera bližeg para (`triplets`), spojeni `B4` i `9D`

* **Razvojni skup `D1_dev` (`median_iqr`, $n_f = 8$, 1.180 putanja):**
  * `B0` (vrijeme): `76,6%` (`Sep = 1,92×`)
  * `B1` (sirovi apsolutni): `29,3%` (`Sep = 0,62×`)
  * `B2` (log-apsolutni): `96,6%` (`Sep = 4,22×`)
  * `B3` (`P_core 8D`): `95,1%` (`Sep = 12,89×`, pomak `0,532`)
  * `B4` (spojeni): `95,9%` (`Sep = 4,44×`, odnosno pod `zscore` `96,8%` i `Sep = 4,31×`)
  * `9D` (`P_core` uz `B/W`): `95,4%` (`Sep = 13,34×`, odnosno pod `zscore` `97,8%` i `Sep = 27,91×`)
* **Prateća mjera bližeg para (`triplets`):**
  * Pod `zscore`: `B0` `80,3%`, `B1` `35,5%`, `B2` `94,9%`, `B3` `96,9%`.
  * Pod `median_iqr`: `B2` `97,0%` naspram `B3` `94,4%`.
* **Vanjska logistička shema pri promjeni obima (`L2`, `median_iqr`):**
  * `B2`: `91,3%` (`Sep = 3,3×`)
  * `B3`: `97,1%` (`Sep = 2,5×`, uz zajedničke familije `95,8%` i `Sep = 2,6×`).

### 4.2 H2: podvarijante, MAE, hibrid, poredak parova i LOCO donje granice

* **Podvarijante razlike Brierove greške ($\mathrm{FCM\text{-}s} - \mathrm{KM\text{-}h}$, `median_iqr`, 95% porodični blok-bootstrap CI):**
  * Ukupno (`8D`, $m = 2{,}0$): `−0,009` (`[−0,028, +0,007]`)
  * `7D` (bez `D_rep/W`): `−0,0332` (`[−0,049, −0,018]`)
  * `9D` (uz `B/W`): `−0,0121` (`[−0,029, +0,002]`)
  * $m = 1{,}5$: `−0,0155` (`[−0,030, −0,003]`)
  * $m = 2{,}5$: `+0,0056`
  * Samo korpus (14 familija): `−0,0180`
* **MAE, hibrid i poredak parova (`zscore`):**
  * Srednja apsolutna greška (MAE): $\mathrm{FCM\text{-}s} - \mathrm{KM\text{-}h} = +0{,}121$ (tvrda rekonstrukcija bolja pod MAE).
  * Hibrid na `L2` ($K = 6$): Brierova greška `0,069` naspram `0,278` (`KM-h` i `FCM-h`) te `0,218` (`KM-s`).
  * Poredak parova ($K = 6$): `KM-h` `92,2%` naspram `KM-s` `97,0%` i `FCM-s` `96,0%`.
* **Dopunska provjera izostavljanja jedne kombinacije (LOCO, `v1.1-zscore`):**
  Za binarni vektor četiri osobine plana $y \in \lbrace 0, 1 \rbrace^4$ i naučene učestalosti
  prototipova $Q = \lbrace q_1, \dots, q_K \rbrace$, teorijske donje granice tvrdog kataloga
  i konveksnog omotača na simpleksu iznose:

  $$E_{\min}^{\mathrm{hard}}(y, Q) = \min_{k} \frac{1}{4} \Vert q_k - y \Vert_2^2, \qquad E_{\min}^{\mathrm{conv}}(y, Q) = \min_{u \in \Delta^{K-1}} \frac{1}{4} \left\Vert \sum_{k=1}^{K} u_k q_k - y \right\Vert_2^2$$

  Numerički ishodi po izostavljenim ćelijama:
  * Ćelija `(0,0,1,1)` pri $K = 6$: $E_{\min}^{\mathrm{hard}} = 0{,}2495$, `KM-h = 0,2563`, `KM-s = 0,1552`, `FCM-s = 0,1736`.
  * Ćelija `(1,0,0,1)` pri $K = 6$: $E_{\min}^{\mathrm{hard}} = 0{,}2145$, `KM-s = 0,1882`.
  * Ćelija `(1,0,1,1)` pri $K = 12$: $E_{\min}^{\mathrm{hard}} = 0{,}2500$, `KM-s = 0,2205`.
  * Kontraprimjer `(1,0,1,0)` pri $K = 6$: `KM-h = 0,2654` naspram `KM-s = 0,2845`.

### 4.3 H3 i L3: preostali skupovi, $K = 12$, `v1.0-frozen`, spajanje familija i Spearmanov koeficijent $r_s$

* **Preostali H3 skupovi (`v1.1-zscore`, $K = 6$, Brierova greška za polaznu procjenu, `KM-h` i `KM-s` uz status uslova `Pravilo A` i `Pravilo B`):**

| Skup (putanje i familije) | Polazna | `KM-h` | `KM-s` | Status uslova prenosa |
| --- | ---: | ---: | ---: | --- |
| Sve putanje H3 panela (42 putanje, 2 familije, 14 novih) | `0,457` | `0,235` | `0,235` | Jedan uslov |
| Parametarski slijepi test (144 putanje, 4 familije) | `0,151` | `0,168` | `0,119` | Meko jedan, tvrdo nijedan |
| Lokalizacijski panel (8 putanja, 2 familije) | `0,470` | `0,408` | `0,311` | Nijedan |
| Stara logistika bez privremenog upisa (72 putanje, 12 familija) | `0,260` | `0,165` | `0,133` | Meko jedan, tvrdo nijedan |
| Novi skup osnovne sheme: nove kombinacije (`L1`, 36 putanja, 3 familije) | `0,645` | `0,385` | `0,410` | Tvrdo jedan (`0,385 <= 0,387`), meko nijedan |
| Novi skup osnovne sheme: kontrola (`L1`, 24 putanje, 4 familije) | `0,350` | `0,413` | `0,305` | Nijedan |

* **Rezolucija $K = 12$ (`v1.1-zscore`):**
  * Topologija sa šest workera: `KM-h = 0,0796` i `KM-s = 0,0577` (oba uslova), dok `FCM-h = 0,0931` ispunjava jedan uslov.
  * Mješoviti panel: `KM-h = 0,1721` (nijedan uslov) naspram `KM-s = 0,1495` (jedan uslov).
  * Stara logistika bez privremenog upisa: `KM-s = 0,1214` i `FCM-s = 0,1134` (oba uslova).
  * Vanjska logistika `L2_all`: `KM-h = 0,2793` i `KM-s = 0,1977` (nijedan uslov). Na tri direktne osobine greška iznosi `0,2712` (tvrdo) i `0,1864` (meko), a na privremenom upisu koordinatora `0,7837` (tvrdo) i `0,4264` (meko).
* **Izvorna verzija `v1.0-frozen` (`median_iqr`):**
  * Pri $K = 6$: na topologijama `6W` i `4R` tvrdi modeli ispunjavaju samo drugi uslov (`Pravilo B`), dok `L2_all` daje `KM-h = 0,2980` i `KM-s = 0,2622` (nijedan uslov).
  * Pri $K = 12$: stara logistika daje `KM-s = 0,1531` (oba uslova), dok `L2_all` daje `KM-h = 0,2906` i `KM-s = 0,2405` (nijedan uslov).
* **Osjetljivost agregacije spajanjem `L2` familija (`v1.1-zscore`, $K = 6$, `KM-s`):**
  * Redom za 8 familija (izvorno), spajanje na 7, 6 i 5 familija te neponderisano po putanjama: `0,2175`, `0,2107`, `0,2219`, `0,2024` i `0,2415` (svih pet varijanti ne ispunjava nijedan uslov).
* **Memorijska studija `L3` (Spearmanov koeficijent korelacije ranga $r_s$ na 6 krivih workera, 15 parova):**
  * Ciljani 2D pokazatelj: `+0,632` (fizički) i `+0,689` (vremenski).
  * Meko FCM pod `zscore`: `+0,582`, a $P_{\mathrm{core}}$: `+0,504`.
  * Pod `median_iqr`: `+0,039` i `0,000`.

### 4.4 Završna kampanja bez privremenog upisa (`Faza 2`): svih 14 SQL familija

Tačne vrijednosti po svih 14 SQL familija (12 osnovnog panela `A1` do `D3` i 2
FDW-G5 kontrole `DF1` i `DF2`, pri čemu 12 tripleta po familiji čine 4
nejednakosti pomnožene s 3 regiona, a izjednačenja se broje strogo kao neuspjeh
`0`), preuzete iz
[`dokazi/07-faza2-obuhvat/faza2_live/faza2_results.json`](../dokazi/07-faza2-obuhvat/faza2_live/faza2_results.json):

| Familija | Scenarij | `11D-BRg` (`zscore`) | `11D-BW` (`zscore`) | `B2-11D` (`zscore`) | `P_core 8D` (`zscore`) | `11D-BRg` (`median_iqr`) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `A1_q6_shipdate` | `A_access` | `12/12` (`23,71×`) | `12/12` (`17,67×`) | `12/12` (`1,13×`) | `0/12` (`0,00×`) | `12/12` (`8,53×`) |
| `A2_q12_receipt` | `A_access` | `12/12` (`17,57×`) | `12/12` (`16,96×`) | `12/12` (`1,35×`) | `0/12` (`0,00×`) | `12/12` (`7,71×`) |
| `A3_q14_part` | `A_access` | `9/12` (`1,45×`) | `9/12` (`1,45×`) | `8/12` (`1,61×`) | `0/12` (`0,00×`) | `9/12` (`1,52×`) |
| `B1_q3_col` | `B_join` | `12/12` (`17,26×`) | `12/12` (`17,45×`) | `0/12` (`0,52×`) | `0/12` (`0,02×`) | `12/12` (`4,89×`) |
| `B2_q5_supp` | `B_join` | `12/12` (`15,77×`) | `12/12` (`16,20×`) | `0/12` (`0,53×`) | `0/12` (`0,02×`) | `12/12` (`4,99×`) |
| `B3_q10_part` | `B_join` | `12/12` (`9,59×`) | `12/12` (`9,60×`) | `2/12` (`0,59×`) | `0/12` (`0,05×`) | `12/12` (`4,45×`) |
| `C1_q1_agg` | `C_skew` | `12/12` (`5,68×`) | `12/12` (`5,70×`) | `12/12` (`1,58×`) | `12/12` (`5,70×`) | `12/12` (`10,63×`) |
| `C2_q3_join` | `C_skew` | `12/12` (`5,59×`) | `12/12` (`5,70×`) | `12/12` (`1,54×`) | `12/12` (`5,70×`) | `12/12` (`10,63×`) |
| `C3_q6_detail` | `C_skew` | `12/12` (`37,39×`) | `12/12` (`37,39×`) | `12/12` (`1,34×`) | `12/12` (`37,39×`) | `12/12` (`104,33×`) |
| `D1_q1_proj` | `D_width` | `12/12` (`61,26×`) | `12/12` (`15,68×`) | `0/12` (`0,65×`) | `0/12` (`0,00×`) | `12/12` (`16,81×`) |
| `D2_q6_proj` | `D_width` | `12/12` (`63,33×`) | `12/12` (`16,21×`) | `0/12` (`0,61×`) | `0/12` (`0,00×`) | `12/12` (`18,91×`) |
| `D3_q12_proj` | `D_width` | `12/12` (`64,56×`) | `12/12` (`15,58×`) | `0/12` (`0,63×`) | `0/12` (`0,00×`) | `12/12` (`21,43×`) |
| `DF1_late_filter` | `D_g5_filter` | `12/12` (`32,43×`) | `12/12` (`32,35×`) | `12/12` (`2,18×`) | `12/12` (`16,50×`) | `12/12` (`51,76×`) |
| `DF2_fetch_size` | `D_g5_fetch` | `12/12` (`4,71×`) | `12/12` (`4,72×`) | `12/12` (`1,09×`) | `12/12` (`4,74×`) | `12/12` (`3,05×`) |
| **Osnovna 4 (`A` do `D`, 12 fam.)** | **Ukupno** | **`97,9%` (`141/144`)** | **`97,9%` (`141/144`)** | **`48,6%` (`70/144`)** | **`25,0%` (`36/144`)** | **`97,9%` (`141/144`)** |

Napomene uz Fazu 2:

* Na scenariju `D_width` (`D1` do `D3`) pod `zscore`, primarni kandidat
  `11D-BRg` postiže zbirno razdvajanje `Sep = 64,14×` (odnosno `89,17×` uz
  jednake grupne težine `eq_group`), dok sekundarni `11D-BW` postiže `16,19×`
  (`22,51×` uz `eq_group`) uz istih `97,9%` tačnih tripleta.
* Pod `median_iqr`, `11D-BRg` zadržava `97,9%` na osnovna četiri scenarija i
  `100,0%` na `DF1` i `DF2`, dok `B2-11D` ostaje na `50,7%` (73 od 144, uz
  `0` od `12` na `D1` do `D3` i `DF2`).
* Jedina tri neuspjela tripleta za `11D-BRg` nastaju u familiji `A3_q14_part`
  (9 od 12, `Sep = 1,45×`), gdje fiksna tabela `part` (64.000 redova) dominira
  nazivnikom $W$ pri četverostrukom skaliranju tabele `lineitem`.

---

## 5. Mapa porijekla aktivnih i historijskih dokaznih paketa

### 5.1 Dva nivoa reprodukcije i komande provjere

Dokazni skup organizovan je u dva nivoa ponovljivosti:

* **Nivo 1 (verifikacija gotovih rezultata, potpuno offline uz Python 3 stdlib i `sha256sum`):**
  provjerava kriptografski integritet svih tabela, fiksiranih modela i brojeva
  u radu bez vanjskih biblioteka i bez preuzimanja eksterne arhive sirovih
  tragova:
  ```sh
  # Izvorni paket (01 do 05, 168 datoteka, netaknut)
  (cd dokazi && sha256sum -c SHA256SUMS)
  python3 dokazi/verify_thesis_numbers.py

  # Aktivni paket ujedinjenog protokola (06-reprezentacije-v1, 38 datoteka)
  (cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS)
  (cd dokazi/06-reprezentacije-v1/protokol && sha256sum -c PROTOCOL_SHA256SUMS && sha256sum -c PROTOCOL_V1_1_SHA256SUMS)
  (cd dokazi/06-reprezentacije-v1/modeli && sha256sum -c MODEL_FREEZE.sha256 && sha256sum -c MODEL_FREEZE_V1_1.sha256)
  python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py

  # Završni paket obuhvata bez privremenog upisa (07-faza2-obuhvat, 21 datoteka)
  (cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS)
  python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py

  # Dopunska validacija i prospektivni paneli (11 i 12)
  (cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
  (cd dokazi/12-makro-profil-i-prenos && sha256sum -c SHA256SUMS)
  ```
* **Nivo 2 (ponovni obračun iz snimljenih izvršenja)** koristi
  [zasebnu arhivu](ARHIVA.md). Tu su upute za preuzimanje, provjeru sadržaja
  i izbor direktorija za svaki postupak. U izdanju 2026.12.23
  `07-nova-mjerenja/INDEKS.csv` vodi do novih snimaka, a
  `08-inventar/INDEKS.csv` povezuje 1.962 izvršenja iz inventara s izvornim
  datotekama. Za ranije oglede sačuvani su i ovi izvori.
  * [`dokazi/06-reprezentacije-v1/rezultati_live/LIVE_TRACE_INDEX.csv`](../dokazi/06-reprezentacije-v1/rezultati_live/LIVE_TRACE_INDEX.csv): **353** arhive (`324` glavne i `29` pilotskih, `1,883 GiB`),
  * [`dokazi/07-faza2-obuhvat/faza2_live/FAZA2_TRACE_INDEX.csv`](../dokazi/07-faza2-obuhvat/faza2_live/FAZA2_TRACE_INDEX.csv): **224** arhive (`168` glavnih i `56` pilotskih, `354,2 MiB`),
  * [`archived-traces.json`](archived-traces.json): 11 referentnih velikih primjera tragova iz arhivskog repozitorija `citracer`, 11 tragova primjera iz rada (`thesis_examples`, čije su sume jednake onima u indeksima paketa `01`, `02` i `10`) te metapodaci kampanje `live-reprezentacije-v1`,
  * detaljna lista komandi za Nivo 2 nalazi se u [`dokazi/06-reprezentacije-v1/PROVENANCE.json`](../dokazi/06-reprezentacije-v1/PROVENANCE.json) (`reproducibility_levels.level_2_full_raw_reproduction.commands`).

### 5.2 Pregled dokaznih paketa (`01` do `12`) i naknadne sinteze

Ukupna provjera direktnog očitavanja u aktivnom protokolu obuhvata **2.123
jedinstvena zapisa**: 1.180 razvojnih (`D1_dev`), 739 retrospektivnih
(`D2_retro_*`) i 204 prospektivna (60 u `L1` i 144 u `L2`).

Važna metodološka napomena o preklapanju paketa `05` i `06`: retrospektivni dio
paketa `06-reprezentacije-v1/` (`D2_retro_panel_h3_panel`) ponovo obrađuje iste
sirove tragove kontrolisanog H3 panela iz paketa
`05-h3-ponavljanje/h3-controlled-panel-v2/` (uz potvrđenih `0 B` unutrašnjeg
privremenog upisa $T_c$), pa ta dva paketa u dijelu H3 panela predstavljaju dva
nivoa analize istih snimaka, a ne dva nezavisna mjerenja.

| Analiza i status | Obuhvaćeni podaci | Dokazni paket i napomena o uticaju $T_c$ |
| --- | --- | --- |
| Validacija Citracera (Poglavlje 6, **aktivan izvor**) | 4 E2E testa, 11 FDW grana u 7 scenarija, panel režijskog troška (5 SQL oblika, `pgbench`, 50 offline paketa), 48 diff parova | [`dokazi/01-tehnicka-validacija/`](../dokazi/01-tehnicka-validacija/). Nije pogođeno starom definicijom $T_c$. |
| H4 skriveni regionalni rad (Poglavlje 7, **aktivan izvor**) | 18 rezultatski jednakih parova (5 spajanja i 13 parova rasporeda shardova), 36 stanja, 72 traga | [`dokazi/02-h4-kompaktan-izlaz/`](../dokazi/02-h4-kompaktan-izlaz/). Mjeri FDW izlaz, repartition razmjenu $D_{\mathrm{rep}}$, $h_s$ i $W_i$. Nije pogođeno definicijom $T_c$. |
| Jedinstveni protokol H1, H2, H3 i L3 (Poglavlja 5, 7, 8, 9 i 10, **aktivan izvor**) | Cijela arhiva od 3.947 putanja (1.180 `D1_dev`, 739 `D2_retro_*`) i 324 prospektivna mjerenja (60 `L1`, 144 `L2`, 120 `L3`) plus 29 pilotskih snimaka | [`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/) (38 datoteka, `SHA256SUMS`, `verify_reprezentacije_v1.py`). Od početka koristi prošireni $T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$. |
| RQ4 ablacije i kampanja bez privremenog upisa (Poglavlja 7, 9 i 10, **aktivan izvor**) | Offline ablacije nad arhivom (3.947 putanja) plus 168 prospektivnih mjerenja bez upisa (56 stanja, 504 putanje) i 56 pilotskih snimaka | [`dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/) (21 datoteka, `FAZA2_TRACE_INDEX.csv` za 224 arhive, `SHA256SUMS`, `verify_faza2_obuhvat.py`). Odvojena činjenična ispravka sastava repartition putanja (svih 74 s regionalnim upisom i 70 od 74 s oba upisa) nalazi se u [`benchmarks/reprezentacije-v1/faza1_prosirivanje/ERRATUM_PHASE1_REPARTITION_SPILL.md`](../benchmarks/reprezentacije-v1/faza1_prosirivanje/ERRATUM_PHASE1_REPARTITION_SPILL.md). Napomena o Scenariju B (`OFFSET 0` naspram `WHERE` i `FILTER`): tekst zaključanog protokola `PROTOKOL_FAZA2_SPILL_FREE_TPCH.md` (`FAZA2_PROTOCOL_SHA256SUMS`) prvobitno je opisivao `OFFSET 0` barijeru (`10%` selektivnost, `10×` tok), dok je pri izradi SQL generatora [`faza2_common.py`](../benchmarks/reprezentacije-v1/faza1_prosirivanje/faza2_common.py), nakon zaključavanja teksta protokola i fiksnih parametara standardizacije nad `D1_dev` (`faza2_scalers_freeze.json`), a prije prvog prolaza tehničkog pilota (`pilot_mechanism_audit_v1_pre_fix.json`: `B1` već bilježi `W = 150.188` i `153.750` te `J_agg = 48.128` i `960.000`, tj. `20×` tok) i prije glavne evaluacije, uvedena realizacija s klauzulom `WHERE` naspram `count(*) FILTER (WHERE ...)` nad tabelom `customer`. Isti pogledi (`v_b1_good` i `v_b1_bad` do `v_b3_good` i `v_b3_bad`) izvršeni su u oba pilotska prolaza i u svih 168 mjerenja glavne kampanje, a zaključane datoteke u `dokazi/07-faza2-obuhvat/` nisu naknadno mijenjane. |
| Revizija analiza, TPC-H `SF=1`, dopunska validacija i prospektivni paneli (Poglavlja 6 do 10, **aktivan izvor**) | Revidirani H1 parovi, upareni i četverorežimski trošak, dvojezgrena ćelija, `nftables` promet, 500-traga H1 kampanja, mikro-panel, stanja `S0` do `S5` i 42 traga WAN prenosa | [`dokazi/08-revizija/`](../dokazi/08-revizija/README.md), [`dokazi/09-tpch-prenos/`](../dokazi/09-tpch-prenos/README.md), [`dokazi/10-tpch-mreza/`](../dokazi/10-tpch-mreza/README.md), [`dokazi/11-dopunska-validacija/`](../dokazi/11-dopunska-validacija/README.md) i [`dokazi/12-makro-profil-i-prenos/`](../dokazi/12-makro-profil-i-prenos/README.md). |
| H3, sintetički ogled u Poglavlju 8 | 90 mjerenih izvršenja, tri izvedbe i pet poređenja sa S0 po izvedbi. Režim je očuvan u 14 od 15 poređenja. | [Protokol S0 do S5](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) i [obračun iz sačuvanih profila i oznaka particija](../evaluacija/h3-odgovori/provjeri.py). |
| H3, raniji dopunski ogled u bilježnici 04 | 21 stanje, 105 tragova, 18 poređenja (obim, raspodjela i kašnjenje): `same_operators`, `same_reduction` i `normalized_flow_stable` iz `physical-comparisons.csv` | [`dokazi/05-h3-ponavljanje/h3-controlled-panel-v2/`](../dokazi/05-h3-ponavljanje/h3-controlled-panel-v2/). Potvrđeno `0 B` unutrašnjeg upisa $T_c$. Historijska binarna kolona `repartition_present` u paketu `05` za familiju `repartition_join` nije mjerodavna (zamijenjena je tačnim očitavanjem u `dokazi/06-reprezentacije-v1/inventar/path_inventory.csv` bez diranja zaključanih datoteka), dok stari 4D model i ostala dva potpaketa iz `05` ostaju historijska referenca. |
| Objedinjena $2 \times 2$ sinteza i evaluacijske bilježnice (Poglavlja 7 do 10, **naknadna sinteza**) | Kompletirani $M \times N$ i $M_1 \times M_2$ blokovi nad fiksiranim parametrima standardizacije i modelima iz paketa `06` i `07` te tekući primjer `LQ1` | Reproducibilno offline kroz četiri izvršene bilježnice, `SHA-256` zaključane CSV ulaze i skriptu `pokreni_evaluaciju.py` u direktoriju [`evaluacija/`](../evaluacija/README.md). Bez ponovnog učenja. |
| Rane istražne faze H1, H2 i stari modeli H3 (**historijska referenca**) | Pojedinačne H1 sonde (72 snimka kontrole opsega), raniji 6D i 4D H2 pokušaji te stari 4D modeli u H3 | [`dokazi/03-h1-pokazatelji/`](../dokazi/03-h1-pokazatelji/), [`dokazi/04-h2-grupisanje/`](../dokazi/04-h2-grupisanje/), stari modeli u [`dokazi/05-h3-ponavljanje/`](../dokazi/05-h3-ponavljanje/) i [`benchmarks/prenos-logistika-v1/`](../benchmarks/prenos-logistika-v1/README.md). Zadržani netaknuti kao historijski zapis. |

---

## 6. Kvantitativni pregled pogođenosti ranijih eksplorativnih čitača definicijom $T_c$

Samo jezgro Citracera nikada nije izostavljalo unutrašnje podplanove
(`citus_internal_stage_plan`), nego su pojedine rane analitičke skripte iz
istražnih paketa `03` i `04` očitavale isključivo vanjski `regional_plan`.
Revizija nad cjelokupnom arhivom od **3.947 putanja** utvrdila je da je takav
nepotpuni čitač izostavljao unutrašnji koordinatorov privremeni upis
($T_{c,\mathrm{internal}}$) u tačno četiri arhivske kampanje:

| Arhivska kampanja | Pogođene putanje i ukupno | Detalji izostavljenog unutrašnjeg upisa $T_{c,\mathrm{internal}}$ | Udio ukupnog $T_c$ |
| --- | ---: | --- | ---: |
| `mixture` | 82 od 240 | Svih 82 putanje imale su isključivo unutrašnji upis, do `502,82 MiB` | `67,0%` |
| `corpus` | 148 od 2.080 | Od toga 8 putanja s isključivo unutrašnjim upisom do `132,85 MiB` | `12,6%` |
| `topology` | 17 od 481 | Svih 17 putanja isključivo unutrašnje, do `13,28 MiB` | `12,3%` |
| `h1_physical` | 36 od 216 | Do `14,74 MiB`, bez uticaja na kontrolu opsega na GAC-u | `10,0%` |
| `h3_panel` | 0 od 210 | `0 B` unutrašnjeg privremenog upisa (potpuno nepogođeno) | `0,0%` |
| Prva logistika | `0` | `0 B` unutrašnjeg privremenog upisa (potpuno nepogođeno) | `0,0%` |

Nijedan raniji rezultat pogođen ovom greškom nije zadržan kao aktivni dokaz u
radu. Svi aktivni nalazi iz Poglavlja 7 do 10 računaju se iz paketa
`06-reprezentacije-v1/`, `07-faza2-obuhvat/`, `08-revizija/`, `11-dopunska-validacija/`
i `12-makro-profil-i-prenos/` s punim obračunom
$T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$.
