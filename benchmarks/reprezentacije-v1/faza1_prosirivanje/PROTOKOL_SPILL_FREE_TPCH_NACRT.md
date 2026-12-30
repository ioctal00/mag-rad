# Nacrt protokola Faze 2 — Namjenski benchmark fizičkih režima bez spilla (TPC-H-inspirisana kampanja, 48 stanja / 144 mjerenja)

> **STATUS:** NACRT ZA ZAJEDNIČKI PREGLED — **nije zamrznut**, infrastruktura nije pokrenuta. Nakon odobrenja zaključava se SHA-256 sumom prije tehničkog pilota i glavnog snimanja.
> **Napomena o opsegu (Zahtjev #7):** Shema i SQL predlošci inspirisani su standardnim TPC-H analitičkim obrascima prilagođenim federiranoj PostgreSQL/Citus topologiji (GAC + 3 regiona EU/US/APAC × 2 workera). Ovo **nije** certificirani niti standardni TPC-H benchmark i ne izvještava se službena TPC-H metrika.

---

## 1. Cilj i jedinstveni eksperimentalni obrazac (`2 strategije × 2 obima`)

Cilj kampanje jeste da na **izvršenjima bez privremenog upisa na disk** ($T_w = T_c = T_{\mathrm{GAC}} = 0$) sistematski ispita:
1. Koje stvarne fizičke promjene postojeći `8D` profil vidi, a koje propušta (i kako se ponaša u odnosu na `B0`, `B1`, `B2` i kandidatski `11D` profil);
2. Koliko tih fizičkih razlika preživljava sažimanje u već zamrznute `8D` prototipove (`KM-hard`, `KM-soft`, `FCM-soft` iz `v1.1-zscore`).

Umjesto uvođenja novih binarnih Brier oznaka (Zahtjev #8), za svaku SQL familiju $f$ i svaki fizički scenarij izvršavaju se tačno **četiri stanja**:

| Stanje | Fizička strategija | Obim podataka | Kontrolisana poređenja unutar familije |
|---|---|---|---|
| **A** | Strategija 1 (efikasna / osnovna) | Obim `S1` (1×) | **Isti režim, različit obim (skaliranje):** `(A, B)` i `(C, D)` |
| **B** | Strategija 1 (efikasna / osnovna) | Obim `S2` (4×) | |
| **C** | Strategija 2 (alternativna / opterećena) | Obim `S1` (1×) | **Različit režim, isti obim (fizička promjena):** `(A, C)` i `(B, D)` |
| **D** | Strategija 2 (alternativna / opterećena) | Obim `S2` (4×) | |

**Budžet mjerenja:** 4 scenarija × 3 nezavisne SQL familije × 4 stanja (`A, B, C, D`) × 3 ponavljanja = **48 eksperimentalnih stanja / 144 mjerena izvršenja** (odvojeno od tehničkog pilota i zagrijavanja). Svi memorijski budžeti postavljaju se dovoljno visoko (npr. `work_mem = 128MB` ili `256MB` na svim slojevima, potvrđeno pilotom) da $T_w = T_c = T_{\mathrm{GAC}} = 0$ na svih 48 stanja.

---

## 2. TPC-H-inspirisana shema (izolovane sheme `tpch_s1` i `tpch_s2`, 16 shardova po regionu)

Deterministički generisane tabele u svakom od 3 regiona (disjunktni rasponi ključeva po regionu `id % 3 = reg_idx`):
- **`orders`** (distribuirana po `o_custkey`, kolocirana s `customer`),
- **`lineitem`** (distribuirana po `l_custkey`, denormalizovani ključ kupca radi čiste kolokacije s `orders` i `customer` — eksplicitno dokumentovana Citus prilagodba; sadrži selektivne datume `l_shipdate`, `l_discount`, `l_quantity` i nekompresibilnu `STORAGE PLAIN` tekstualnu kolonu `l_payload` fiksne širine ~`900 B` za Scenarij D bez TOAST artefakta),
- **`customer`** (distribuirana po `c_custkey`; plus paralelna kopija **`customer_skew`** i **`orders_skew`** za Scenarij C s identičnim redovima i 80% redova koncentrisanih na jednom distribucijskom ključu radi $\mathrm{ISF}_W \ge 0{,}35$),
- **`part`** i **`supplier`** (referentne tabele, `create_reference_table`, za kolocirana višestruka spajanja bez nenamjernog repartitiona).

Obim: `S1` (npr. ~`60.000` `orders`, ~`240.000` `lineitem` po regionu) i `S2` (`4×`: ~`240.000` `orders`, ~`960.000` `lineitem` po regionu), uz provjeru da pri `S2` nijedno stanje ne prelazi u spill.

---

## 3. Četiri fizička scenarija (3 TPC-H-inspirisane SQL familije po scenariju)

### Scenarij A — Strategija pristupa osnovnim podacima (`Index` vs `Seq Scan`, bez spilla)
- **Zasnovan na TPC-H obrascima:** Q6 (selektivni raspon `l_shipdate` + `l_discount`), Q12 (selektivni `l_receiptdate` + `l_shipmode`), Q14 (selektivni `l_shipdate` uz referentni `part`).
- **Kontrolisana varijacija:** Strategija 1 koristi postojeći B-tree indeks (`enable_seqscan = off` ili selektivan opseg sa potvrđenim `Index Scan` / `Bitmap Heap Scan`), dok Strategija 2 koristi `Seq Scan` nad istom tabelom (`enable_indexscan = off, enable_bitmapscan = off` na sesiji ili paralelan neindeksiran pogled/tabelu — bez izmjene SQL rezultata).
- **Uslov pilota (Zahtjev #5):** Pilot **NE zahtijeva** unaprijed zadan prag prednosti koordinate `A_w/W`. Potvrđuje isključivo: (1) stvarno različitu strategiju pristupa u zabilježenim planovima (`Index Scan`/`Bitmap Heap Scan` naspram `Seq Scan`), (2) bit-identičan `result_sha256` i (3) $T_w = T_c = T_{\mathrm{GAC}} = 0$.

### Scenarij B — Eksplozija međurezultata u spajanju (rano vs kasno filtriranje, bez spilla)
- **Zasnovan na TPC-H obrascima:** Q3 (`customer ⋈ orders ⋈ lineitem`), Q5 (`customer ⋈ orders ⋈ lineitem ⋈ supplier`), Q10 (`customer ⋈ orders ⋈ lineitem` uz filtriranje statusa/segmenta).
- **Kontrolisana varijacija:** Strategija 1 primjenjuje selektivne filtere **prije** M:N spajanja (npr. mali podskup kupaca/stavki -> nizak $J_{\mathrm{agg}}/W$), dok Strategija 2 (kroz `MATERIALIZED` CTE ili kasni filter iznad spajanja `orders ⋈ lineitem` sa višekratnim podudaranjem po `custkey`/kategoriji) stvara stvarnu eksploziju međurezultata prije završnog filtera i agregacije (visok $J_{\mathrm{agg}}/W \gg 1$), zadržavajući **identičan konačni SQL rezultat** (`result_sha256`) i nulti spill.
- **Uslov pilota:** Potvrda stvarne razlike izvršenih JOIN emisija ($J_{\mathrm{agg}}$), identičnog `result_sha256` i $T_w = T_c = T_{\mathrm{GAC}} = 0$.

### Scenarij C — Neravnomjernost raspodjele rada među workerima (ravnomjerno vs skew, bez spilla)
- **Zasnovan na TPC-H obrascima:** Q1 (agregacija nad `lineitem`), Q3 (kolocirano spajanje `orders ⋈ lineitem` + regionalna agregacija), Q6 (filtrirani sken `lineitem` bez regionalne agregacije).
- **Kontrolisana varijacija:** Strategija 1 čita ravnomjerno distribuirane tabele ($\mathrm{ISF}_W < 0{,}05$), dok Strategija 2 čita tabelu s identičnim redovima distribuiranu po neuravnoteženom ključu ($\mathrm{ISF}_W \ge 0{,}35$).
- **Uslov pilota:** Bit-identičan `result_sha256`, $\mathrm{ISF}_W$ kontrast i $T_w = T_c = T_{\mathrm{GAC}} = 0$.

### Scenarij D — Širina WAN / FDW prenosa (rana vs kasna projekcija, bez spilla) (Zahtjev #6)
- **Zasnovan na TPC-H obrascima:** Q1/Q6/Q12 detaljni FDW dohvat ka GAC-u bez regionalne agregacije (isti broj prenesenih redova $R_g = C$, isti $\mathrm{DRF}$ i nulti spill).
- **Primarni dizajn (ekvivalentna rana naspram kasne projekcije — isti konačni rezultat):**
  - Strategija 1 (*rana projekcija*): regionalni FDW pogled prenosi samo uske numeričke kolone (`~50 B/red`), a GAC računa `SELECT k, count(*), sum(v) ... GROUP BY k`.
  - Strategija 2 (*kasna projekcija*, **identičan konačni rezultat**): GAC referencira široku `NOT NULL` kolonu `l_payload` (`~900 B/red`, `STORAGE PLAIN`, bez TOAST-a) kroz rezultatski identičan izraz koji `postgres_fdw` ne može odbaciti na udaljenoj strani (npr. `count(l_payload)` umjesto `count(*)` ili GAC `WHERE octet_length(l_payload) >= 0` iznad `UNION ALL`), čime `postgres_fdw` zaista prenosi ~`15×–20×` više nepotrebnih TCP bajtova `B` za potpuno isti konačni rezultat (`result_sha256`).
- **Transparentni rezervni plan (ako pilot pokaže artefakt):** ako tehnički pilot pokaže da PostgreSQL 18 `postgres_fdw` ili lokalni planer spušta `octet_length(l_payload) >= 0` na koordinator ili uvodi neočekivane dodatne operatore, Scenarij D se unaprijed i transparentno razdvaja na: (D-opt) ekvivalentnu ranu vs kasnu projekciju za familije gdje prolazi čisto bez dodatnih mehanizama, i/ili (D-širina) čisti kontrolisani test širine FDW toka (uska vs široka projekcija istih redova), bez predstavljanja testa širine kao optimizacije ekvivalentnog rezultata.

---

## 4. Evaluacija reprezentacija, primarni kriterij i odluka o prototipovima (Zahtjevi #8 i #9)

### 4.1. Upoređene reprezentacije (svi skaleri fiksirani isključivo na `D1_dev`, bez refita na novim podacima!)
1. Polazne reference: **`B0_time_fdw`**, **`B1_match_8D`**, **`B2_match_8D`**.
2. Postojeći profil: **`P_core 8D`** (`eq_coord` i `eq_group` s fiksnim $1/|F_g|$).
3. Kandidatsko proširenje: **`P_cand 11D`** (`+ B/W, A_w/W, J_agg/W`, `eq_coord` i `eq_group`; plus unaprijed registrovana dijagnostička varijanta **`11D-BRg`** sa `B/R_g` umjesto `B/W` i usporedba `J_agg/W` vs `J_max_single/W`).
4. Postojeći zamrznuti `8D` prototipovi (`v1.1-zscore`, `K = 6` i `K = 12`): **`KM-hard`**, **`KM-soft`**, **`FCM-soft`** (rekonstruisani profili bez ponovnog učenja).

### 4.2. Primarni kriterij (jedinstveni obrazac `A, B, C, D` — bez novih binarnih Brier ciljeva)
Za svaku SQL familiju $f$ (i po regionu $r \in \{\mathrm{eu, us, apac}\}$), računa se četiri direktna poređenja parova u standardizovanom prostoru:
- $d(A, B) < d(A, C)$ i $d(C, D) < d(B, D)$ (stopa očuvanja fizičke razlike kroz 4× skaliranje, tj. udio zadovoljenih nejednakosti),
- AUROC razdvajanja skupa parova iste strategije `{(A, B), (C, D)}` naspram parova različite strategije `{(A, C), (B, D)}`,
- Faktor razdvajanja $\mathrm{Sep} = \mathrm{med}(d_{\mathrm{diff}}) / \mathrm{med}(d_{\mathrm{scale}})$.

Rezultati se izvještavaju **odvojeno za svaki od 4 scenarija (A, B, C, D)**, a ne samo kao jedan ukupni prosjek.

### 4.3. Odluka o `11D` prototipskim modelima (Zahtjev #9)
U skladu s Faza 1 revizijom (`max J_agg/W = 0,999` u `D1_dev`, nula `Index Scan` parova u `L1–L3`), **Faza 2 primarno evaluira reprezentacije i već zamrznute `8D` prototipove**. Eventualno treniranje i zamrzavanje `11D` prototipskih modela nad `D1_dev` ima smisla samo ako zajednički procijenimo da želite demonstrirati i `zero-refit` prenos `11D` klastera na poznate/neviđene dimenzije (uz eksplicitnu najavu da trening korpus nema primjere exploding joina).

---

## 5. Plan pojednostavljenja rukopisa nakon Faze 2 (usaglašavanje s recenzentom §8)

Pri završnoj integraciji u `teorija/` glavni tekst se **ne proširuje za novih 20 stranica**, nego se sažima i preslaguje oko četiri jasna pitanja:
- **Pogl. 8 (H4):** *Šta moramo mjeriti?* (neizmijenjeno).
- **Pogl. 9 (H1 + RQ4):** *Kako predstaviti izmjereni rad i koji pokazatelji nose signal?* — sistematska motivacija dimenzija izvršenja, ablacija 5 fizičkih grupa + jednake grupne težine (RQ4), `S0`/`S+` (bez spilla i uz stalni spill), te 4-scenarijski `8D` vs `11D` (`A, B, C, D`) test bez spilla.
- **Pogl. 10 (H2):** *Koliko gubimo grupisanjem?* — `2×2` ablacija, `K = 6` naučeni prototipovi, deterministička referenca kompresije i očuvanje fizičkih razlika u zamrznutim `KM-hard` vs `KM-soft` profilima.
- **Pogl. 11 (H3):** *Možemo li isti opis koristiti drugdje?* — sažeti prenos na topologije, logistiku `L2`, `L3` sažetak i granice pristrasnosti kataloga.
- **Pogl. 12:** ugraditi eksplicitno ograničenje o 100 TB bazama, zasićenju binarnog spilla i nepokrivenim produkcijskim problemima (prva primjedba recenzenta).
- **Prilog B:** premjestiti tehničke podtabele (`median_iqr` podvarijante, detaljne pragove Pravila B po metodi, LOCO ćelije i 8→7→6→5 osjetljivost spajanja familija) radi čiste čitljivosti glavnog teksta.
