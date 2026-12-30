# Offline dopuna: važnost pokazatelja, indeksi valjanosti i reproducibilnost

Datum: 2026-12-01. Analiza je u potpunosti offline: nema kontakta s klasterom i nema ponovnog učenja modela. Svi centri učitavaju se iz zaključanih fajlova.

## Reprodukcija

```sh
python3 dokazi/11-dopunska-validacija/offline-prijava/izracunaj.py   # ~2 s, numpy + pandas
```

| Fajl | Sadržaj |
| --- | --- |
| `izracunaj.py` | Jedina skripta. Prvo provjerava da projekcija vjerno reproducira zaključane fitove (46 provjera), zatim računa sve tabele. |
| `vaznost_I_jm.csv` | Dugi format: $\mu_{j,m}$, $I_{j,m}$, $\lvert v_{j,m}\rvert$ (FCM i K-means), $I$ u sirovom omjeru, povratno transformisani centar. |
| `vaznost_I_jm_matrica.csv` | Matrica $6\times 8$ za $I_{j,m}$. |
| `vaznost_top3.csv` | Top 3 po $I_{j,m}$ i po $\lvert v_{j,m}\rvert$ te njihovo slaganje. |
| `vaznost_po_grupi.csv` | Udio $\sum_{m\in G} I_{j,m}^2 / \sum_m I_{j,m}^2$ po fizičkoj grupi iz RQ4. |
| `ablacija_dodjele_po_grupi.csv` | Opisna offline ablacija: udio dominantnih putanja koje zadržavaju prototip kad se grupa izbaci iz udaljenosti. |
| `valjanost_zakljucani_centri.csv` | Silhouette, CH, DB, FPC, PE i Xie–Beni za $K = 2, 4, 6, 8, 12, 16$. |
| `silhouette_po_izrazenosti_pripadnosti.csv` | Silhouette za FCM $K=6$ po razredu $\max_j u_j$. |
| `fpc_po_skupu_projekcija.csv` | FPC i PE kad se svih 12 skupova iz `putanje.csv` projektuje na zaključane FCM centre. |
| `rezultati.json` | Sve kontrolne provjere, sažeci, `sweep.csv`, verzije okruženja i SHA-256 ulaza. |

### Ulazi (SHA-256 u `rezultati.json`)

- `evaluacija/podaci/putanje.csv`: razvojni skup (`skup == "razvojni"`) ima 1.180 putanja i 20 SQL familija.
- `evaluacija/podaci/fiksirani_model.json`: z-skala te K-means i FCM ($m=2$) centri za $K=6$.
- `dokazi/06-reprezentacije-v1/modeli/model_freeze_v1_1_zscore.json`, `P_core_8D.by_K`: zaključani centri za $K = 2, 4, 6, 8, 12, 16$. Za $K=6$ su bit-identični centrima iz `fiksirani_model.json`.
- `dokazi/06-reprezentacije-v1/modeli/learned_prototypes_k6.json`: zaključani $n_{\mathrm{dom}}$ i $\sum u$ po prototipu.
- `dokazi/04-h2-grupisanje/path-clustering-v2/sweep.csv`: istorijski pregled $K = 2..6$.

### Kontrola vjernosti (46/46 OK)

Iz zaključanih centara ponovo se dobijaju sve sačuvane veličine:

- Sredina i populacijska devijacija log-omjera na 1.180 putanja odgovaraju z-skali (tolerancija $10^{-9}$).
- FCM ciljna funkcija $J_2 = \sum u^2 d^2$ i K-means SSE odgovaraju sačuvanim vrijednostima (`objective`) za svih 12 kombinacija $K$ i algoritma (tolerancija $10^{-3}$). Za $K=6$ to su $J_2 = 767{,}757$ i SSE $= 1.592{,}903$.
- $n_{\mathrm{dom}}$ i $\sum_e u_j(e)$ odgovaraju datoteci `learned_prototypes_k6.json` za svih šest FCM i svih šest K-means prototipova.
- K-means centri jednaki su sredinama klastera (Lloydov fiksni punkt, $\le 2\cdot10^{-7}$). FCM centri zadovoljavaju $v_j=\sum u^2 z/\sum u^2$ (tolerancija $10^{-3}$).
- 12 povratno transformisanih koordinata izvornog kataloga $K=6$ reproducira se na prikazanu decimalu.

Pripadnost je standardna FCM formula za $m=2$: $u_{j}(e) = d_{j}^{-2}(e) / \sum_k d_{k}^{-2}(e)$. Ista je formula korištena u notebooku `03_h2_prototipovi.ipynb`.

---

## 1. Važnost pokazatelja $I_{j,m}$ (prijava, Odj. 1.8)

Formula se primjenjuje doslovno: $\mu_{j,m}=\sum_e u_j(e)x_m(e)/\sum_e u_j(e)$, a zatim $I_{j,m}=\lvert\mu_{j,m}-\bar x_m\rvert/s_m$. Računa se nad 1.180 razvojnih putanja i zaključanim FCM $K=6$ članstvom.

- **Transformisani prostor $\tilde x_m$ i z-prostor daju identičan $I_{j,m}$.** Razlika je ispod $10^{-10}$ jer je z afina transformacija od $\tilde x$. U z-prostoru vrijedi $\bar x=0$ i $s=1$, pa je $I_{j,m} = \lvert\mu^{z}_{j,m}\rvert$.
- **U tvrdoj varijanti ($u\in\{0,1\}$, K-means), $I_{j,m}=\lvert v_{j,m}\rvert$ tačno.** Centar je sredina dominantnih članova.
- **U FCM varijanti $\mu$ koristi težine $u$, a centar $v$ težine $u^2$.** Zato je $I_{j,m}$ sistematski manji od $\lvert v_{j,m}\rvert$ (medijan omjera 0,694), jer djelimične pripadnosti drugih putanja vuku prosjek prema globalnoj sredini. Poredak ostaje praktično isti. Pearsonova korelacija iznosi 0,991, a Spearmanova 0,832; niža rang-korelacija dolazi od vrijednosti blizu nule. Najvažniji pokazatelj isti je u **6/6** prototipova, a skup top 3 u **4/6**. Kod C2 i C4 razlikuje se samo treće mjesto, gdje je $I\le0{,}30$.

### Matrica $I_{j,m}$ (FCM $K=6$, z-prostor; predznak $\mu^z$ u zagradi kod $I\ge1$)

| FCM | arhetip (K-means) | $n_{\mathrm{dom}}$ | DRF | $T_w/W$ | $T_{w,\max}/W$ | $T_c/W$ | ISF$_W$ | $C/K_fS_f$ | $R_f/C$ | $D_{\mathrm{rep}}/W$ |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| C0 | prolazni tok (C2) | 722 | 0,42 | 0,36 | 0,36 | 0,41 | 0,26 | 0,45 | 0,33 | 0,24 |
| C5 | snažna redukcija u regionu (C5) | 165 | **1,78 (+)** | 0,20 | 0,20 | **1,40 (−)** | 0,03 | **1,85 (−)** | 0,30 | 0,20 |
| C4 | dvostruki privremeni upis (C3) | 77 | 0,30 | **1,52 (+)** | **1,49 (+)** | 0,06 | 0,06 | 0,11 | 0,17 | 0,08 |
| C1 | neravnomjerni workeri (C0) | 73 | 0,12 | 0,22 | 0,22 | **1,45 (−)** | **2,67 (+)** | 0,99 | **1,80 (+)** | 0,15 |
| C2 | GAC odbacuje redove (C1) | 73 | 0,09 | 0,19 | 0,19 | 0,20 | 0,08 | 0,19 | **1,38 (+)** | 0,13 |
| C3 | repartition i dvostruki upis (C4) | 70 | 0,11 | **2,31 (+)** | **2,33 (+)** | 0,29 | 0,22 | 0,28 | 0,07 | **3,00 (+)** |

### Top 3 po prototipu i vodeće povratno transformisane koordinate

| FCM (arhetip) | Top 3 po $I_{j,m}$ | Top 3 po $\lvert v_{j,m}\rvert$ | Vodeće koordinate centra u izvornom katalogu |
| --- | --- | --- | --- |
| C1 neravnomjerni workeri | ISF$_W$ 2,67; $R_f/C$ 1,80; $T_c/W$ 1,45 (−) | 3,40; 2,46; 1,80 (isti) | ISF$_W$ 0,98; $R_f/C$ 0,71 ✓ |
| C2 GAC odbacuje redove | $R_f/C$ 1,38; $T_c/W$ 0,20; $C/K_fS_f$ 0,19 | $R_f/C$ 2,09; $C/K_fS_f$ 0,46; DRF 0,41 | $R_f/C$ 0,62 ✓; $T_c/W$ 41,4 je čest, nije razlikujući |
| C3 repartition i dvostruki upis | $D_{\mathrm{rep}}/W$ 3,00; $T_{w,\max}/W$ 2,33; $T_w/W$ 2,31 | 3,80; 2,80; 2,77 (isti) | $D_{\mathrm{rep}}/W$ 50,4; $T_w/W$ 108; $T_{w,\max}/W$ 56,8 ✓ |
| C4 dvostruki privremeni upis | $T_w/W$ 1,52; $T_{w,\max}/W$ 1,49; DRF 0,30 | $T_w/W$ 2,06; $T_{w,\max}/W$ 2,01; $C/K_fS_f$ 0,39 | $T_w/W$ 37,4; $T_{w,\max}/W$ 20,4 ✓; $T_c/W$ 31,7 ima $I=0{,}06$ |
| C5 snažna redukcija u regionu | $C/K_fS_f$ 1,85 (−); DRF 1,78; $T_c/W$ 1,40 (−) | 2,17; 2,03; 1,64 (isti) | DRF 1.095 i $C/K_fS_f$ 0,06 ✓ |
| C0 prolazni tok | $C/K_fS_f$ 0,45; DRF 0,42 (−); $T_c/W$ 0,41 | 0,50; 0,48; 0,43 (isti) | $T_c/W$ 46,6; svi $I\le0{,}45$ |

Tumačenje:

1. **Pet manjih prototipova ima po jedan do tri pokazatelja s $I\ge1{,}4$. To su upravo vodeće koordinate kataloga $K=6$.** Formula iz prijave tako nezavisno potvrđuje nazive arhetipova.
2. **$T_c/W$ (upis koordinatora) nije razlikujući kada je visok.** Upis koordinatora ima 81,6% razvojnih putanja, pa globalna sredina već odgovara visokom $T_c/W$. Zato je $I=0{,}06$ kod C4 i $0{,}20$ kod C2, iako je apsolutni nivo visok. $T_c/W$ postaje važan samo kad izostaje, uz $\mu^z<0$ kod C1 i C5.
3. **Dominantni C0 (61,2% putanja) ima sve $I_{j,m}\le0{,}45$.** Po konstrukciji je blizu globalne sredine i opisuje polazni režim, a ne izdvojen mehanizam, što predstavlja ograničenje formule pri neuravnoteženim klasterima.
4. **Bez transformacije $\ln(1+x)$ formula gubi teške repove.** U sirovom omjeru $I$ za DRF kod C5 pada s 1,78 na 0,43, a za $T_c/W$ kod C1 s 1,45 na 0,48, jer $s_m$ određuju ekstremi. Ovo opravdava primjenu formule nad $\tilde x_m$.

### Veza s ablacijom grupa (RQ4)

**Udio $\sum_{m\in G}I_{j,m}^2/\sum_m I_{j,m}^2$ po fizičkoj grupi**:

| FCM | spill ($T_w,T_{w,\max},T_c$) | repartition | neravnomjernost | GAC filter | FDW dohvat | regionalna redukcija |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| C4 dvostruki upis | **0,969** | 0,001 | 0,001 | 0,007 | 0,003 | 0,020 |
| C3 repartition + upis | **0,543** | **0,450** | 0,003 | 0,000 | 0,004 | 0,001 |
| C1 neravnomjerni | 0,162 | 0,002 | **0,524** | 0,239 | 0,072 | 0,001 |
| C2 GAC odbacuje | 0,053 | 0,008 | 0,003 | **0,914** | 0,018 | 0,004 |
| C5 redukcija | 0,233 | 0,004 | 0,000 | 0,010 | **0,391** | **0,362** |
| C0 prolazni tok | 0,411 | 0,056 | 0,064 | 0,108 | 0,193 | 0,168 |

**Nova opisna offline ablacija dodjele.** Grupa se izbacuje iz udaljenosti, a centri ostaju zaključani. Tabela prikazuje udio dominantnih putanja koje zadržavaju prototip:

| uklonjena grupa | C4 dvostruki upis | C3 repart.+upis | C1 neravnom. | C2 GAC | C0 | ukupno |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| spill | **46,8%** | 100% | 100% | 97,3% | 91,3% | 90,7% |
| repartition | **80,5%** (→ C3) | 98,6% | 100% | 100% | 100% | 98,6% |
| neravnomjernost | 100% | 100% | **74,0%** | 95,9% | 100% | 98,1% |
| GAC filter | 100% | 100% | 100% | **37,0%** | 60,9% | 71,2% |

Svaki prototip gubi identitet samo kad se ukloni grupa koja nosi njegov $I_{j,m}$. To je isti obrazac kao u RQ4 (Pogl. 9): bez spill grupe prepoznavanje pada na 0%, bez repartitiona na 50% (12/24), a bez neravnomjernosti na 8,3%. Bez $D_{\mathrm{rep}}/W$ 19,5% putanja C4 prelazi u C3, pa repartition ostaje jedina koordinata koja razdvaja dva spill režima. To je ekvivalent 50% razdvajanja u RQ4. **Ograda:** ova ablacija dodjele je nova, opisna i nad razvojnim skupom. Ne zamjenjuje RQ4 ablaciju na logističkoj shemi, koja mjeri razdvajanje parova.

---

## 2. Indeksi valjanosti klastera (Cilj 4 prijave)

### 2a. Postojeći `sweep.csv` (path-clustering-v2): drugi skup podataka

Ovaj skup je raniji i različit od 1.180/8D skupa: 936 putanja, 444 stanja, 6D profil, $\ln(1+x)$ i z-skala, $K=2..6$, sjemena 0–9.

| $K$ | prihvatljiv | silhouette FCM | silhouette K-means | zajednički |
| ---: | :---: | ---: | ---: | ---: |
| 2 | da | 0,534 | 0,552 | 0,543 |
| 3 | da | 0,527 | 0,557 | 0,542 |
| 4 | da | 0,583 | 0,606 | 0,595 |
| 5 | da | 0,649 | 0,649 | **0,649** (izabran) |
| 6 | ne (min. udio 3,6% < 5%) | 0,682 | 0,683 | 0,683 |

### 2b. Zaključani 8D modeli na 1.180 razvojnih putanja (bez ponovnog učenja)

Svi centri dolaze iz `model_freeze_v1_1_zscore.json` (`P_core_8D`). Silhouette je euklidski i računa se nad dominantnim oznakama: $\arg\min d$ za K-means i $\arg\max u$ za FCM. Za singleton vrijedi $s=0$.

| $K$ | alg. | silhouette | FPC | FPC$_{\mathrm{norm}}$ | PE$_{\mathrm{norm}}$ | Xie–Beni | CH | DB | najmanji klaster |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | K-means | 0,530 | 0,784 | 0,569 | 0,505 | 0,261 | 493 | 1,147 | 239 |
| 2 | FCM | 0,530 | 0,790 | 0,579 | 0,469 | 0,388 | 435 | 1,405 | 304 |
| 4 | K-means | 0,665 | 0,779 | 0,706 | 0,326 | 0,075 | 948 | 0,691 | 80 |
| 4 | FCM | 0,650 | 0,798 | 0,730 | 0,294 | **0,081** | 899 | 0,662 | 83 |
| **6** | **K-means** | **0,686** | 0,787 | 0,744 | 0,277 | 0,089 | 1.157 | 0,553 | 70 |
| **6** | **FCM** | **0,687** | **0,804** | **0,764** | **0,253** | 0,108 | 1.155 | 0,546 | 70 |
| 8 | K-means | 0,692 | 0,765 | 0,731 | 0,278 | 0,114 | 1.159 | 0,617 | 32 |
| 8 | FCM | 0,685 | 0,781 | 0,749 | 0,259 | 0,141 | 1.138 | 0,544 | 18 |
| 12 | K-means | 0,715 | 0,762 | 0,740 | 0,256 | 0,119 | 1.314 | 0,573 | 12 |
| 12 | FCM | 0,573 | 0,703 | 0,676 | 0,291 | 0,613 | 1.252 | 0,710 | 16 |
| 16 | K-means | 0,727 | 0,742 | 0,725 | 0,259 | 0,156 | 1.552 | 0,570 | 4 |
| 16 | FCM | 0,480 | 0,670 | 0,648 | 0,290 | 1,774 | 1.281 | 0,772 | 14 |

Neizrazite indekse (FPC, PE, Xie–Beni) uvijek računa FCM pripadnost $m=2$ prema datim centrima. Normalizacije su FPC$_{\mathrm{norm}}=(K\cdot\mathrm{FPC}-1)/(K-1)$ i PE$_{\mathrm{norm}}=\mathrm{PE}/\ln K$.

Za fiksirani FCM model s $K=6$ dobija se:

- silhouette 0,687 (K-means 0,686), FPC 0,804, normalizovani FPC 0,764, normalizovana PE 0,253, Xie–Beni 0,108, CH 1.155 i DB 0,546;
- **Za FCM, $K=6$ ima najviši silhouette, FPC i FPC$_{\mathrm{norm}}$ te najnižu PE** od svih zaključanih $K$. Xie–Beni je najniži za $K=4$ (0,081), dok $K=6$ ima 0,108 i drugo je mjesto. DB je praktično jednak za $K=6$ i $K=8$ (0,546 i 0,544).
- Silhouette za K-means raste monotono do $K=16$ (0,727), dok najmanji klaster pada na 4 putanje. Sam geometrijski indeks bi zato birao fragmentisan katalog.

### 2c. Zašto indeksi valjanosti ne mjere ono što mjere MSE i MAE

Silhouette i Xie–Beni ocjenjuju geometrijsko razdvajanje dominantnih oznaka. FPC i PE ocjenjuju samo koliko su pripadnosti oštre. Nijedan ne pita da li sažetak čuva dijagnostičku informaciju o putanji, a na mješovitim režimima kažnjavaju upravo ono što FCM treba izraziti:

- Na razvojnom skupu, FCM $K=6$ silhouette po razredu $\max_j u_j$ iznosi: **< 0,5: 141 putanja (11,9%), $\bar s = 0{,}299$**; 0,5–0,7: 40, $0{,}471$; 0,7–0,9: 214, $0{,}643$; **≥ 0,9: 785, $\bar s=0{,}779$**.
- Projekcija na zaključane FCM centre (`fpc_po_skupu_projekcija.csv`) daje: razvojni FPC 0,804 (norm. 0,764); **mješoviti panel 0,283 (norm. 0,140, 72,1% putanja s $u_{\max}<0{,}5$)**; nova logistika 0,308; novi skup s novim kombinacijama 0,214 i kontrolom 0,202 (100% ispod 0,5). Topologije imaju 0,63–0,68.
- Indeks bi ovakve putanje proglasio lošim grupisanjem, iako je raspršeno članstvo očekivano za koegzistenciju dva mehanizma. Da li je ta raspodjela dijagnostički tačna mjere tek MSE i MAE iz Pogl. 10:
  - gubitak sažimanja na logistici: K-means tvrdo 0,270, K-means meko 0,213, FCM meko 0,218;
  - LQ1 MAE: tvrdo 0,783, meko 1,204;
  - direktno očitavanje ima 0 neslaganja.

Indeksi valjanosti zato ostaju kontrola geometrije i izbora $K$. Odluka o H2 ostaje na vjernosti rekonstrukcije.

---

## 3. Reproducibilnost i verzije softvera

| Komponenta | Verzija | Izvor |
| --- | --- | --- |
| PostgreSQL (klaster) | 18.4 (Ubuntu 18.4-1.pgdg22.04+1), x86_64 | `dokazi/06-reprezentacije-v1/rezultati_live/before_cluster_state.json`, `dokazi/07-faza2-obuhvat/faza2_live/before_cluster_state.json` |
| Citus | 14.0.1 (paket `postgresql-18-citus-14.0`, ekstenzija 14.0-1) | `dokazi/01-tehnicka-validacija/collector-clean-baseline-v1/postflight.json`, `infra/ansible/group_vars/all.yml` |
| Ekstenzija `citracer_pg` | 0.10.0 | `citracer/extensions/citracer_pg/citracer_pg.control` i postflight zapisi |
| Python paket `citracer` | 0.1.0 (`requires-python >= 3.12`) | `citracer/pyproject.toml`, `src/citracer/__init__.py` |
| Izvorni commitovi prenosa | citracer `2ef42d7286351af4eccff220066e06deb5348dbc`, infra `e364fcccf0a7cd7fe06576a1e6925ac84c2a11ad` | `provenance/code-import.json` |
| Offline analiza | Python 3.12.3, numpy 1.26.4, pandas 3.0.2, Ubuntu 24.04.4 (WSL2) | ovaj direktorij |

Lokalni `pg_config` je PostgreSQL 16.14 i koristi se samo za lokalne testove ekstenzije, a ne za klaster mjerenja (`provenance/migration-validation.json`).

Offline komande provjere iz korijena paketa:

```sh
(cd dokazi && sha256sum -c SHA256SUMS)                                                                                           # 168/168 OK
python3 dokazi/verify_thesis_numbers.py                                                                                          # 62/62 OK
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)                                                                                # 16/16 OK
python3 evaluacija/pokreni_evaluaciju.py --provjeri                                                                              # 4 notebooka, 9+38+41+38 = 126 OK
(cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS) && python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py   # 38 OK, ALL PASSED
(cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS) && python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py               # 21 OK, ALL PASSED
(cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
python3 dokazi/11-dopunska-validacija/offline-prijava/izracunaj.py                                                               # 46/46 OK
```

## Veza s rukopisom

Odjeljak 9.4 opisuje šest grupa. Silueta i koeficijent particije navedeni su u Prilogu A.5.
Na Slici 41 su medijani po dominantnim grupama u izvornim jedinicama,
a na Slici 44 u Prilogu A.7 odstupanja grupa ponderisana pripadnošću.
Ovdje sačuvani centri i mjere važnosti pripadaju ranijoj analizi.
[Provjera doprinosa pokazatelja](../../../evaluacija/osjetljivost/README.md)
za RQ4 u Tabeli 24 uključuje ponovno učenje modela.
