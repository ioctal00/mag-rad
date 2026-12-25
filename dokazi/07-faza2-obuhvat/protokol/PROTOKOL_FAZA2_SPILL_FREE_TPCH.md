# Zaključani protokol Faze 2 — Namjenski benchmark fizičkih režima bez spilla (TPC-H-inspirisana kampanja)

> **STATUS:** **ZAKLJUČAN PROTOKOL (`v2.0-frozen`)** — sve 10 završnih korekcija recenzenta ugrađene prije tehničkog pilota i glavne kampanje. Svi skaleri i definicije zaključani su SHA-256 manifestom (`FAZA2_PROTOCOL_SHA256SUMS`, `faza2_scalers_freeze.json`). Postojeći dokazni paketi (`dokazi/01–06`) i zamrznuti modeli (`v1.0-frozen`, `v1.1-zscore`) ostaju potpuno netaknuti.
> **Napomena o opsegu:** Shema i SQL predlošci inspirisani su standardnim TPC-H analitičkim obrascima prilagođenim federiranoj PostgreSQL 18 / Citus topologiji (GAC + 3 regiona `eu`, `us`, `apac` × 2 workera). Ovo **nije** certificirani niti standardni TPC-H benchmark i ne izvještava se službena TPC-H metrika.

---

## 1. Cilj, struktura budžeta i jedinstveni obrazac `A–B–C–D`

Cilj ove završne eksperimentalne dopune jeste da na **izvršenjima bez privremenog upisa na disk** ($T_w = T_c = T_{\mathrm{GAC}} = 0$) sistematski i transparentno utvrdi:
1. Koje stvarne fizičke promjene postojeći profil `P_core 8D` razlikuje, a na koje je slijep;
2. Šta donosi prošireni kandidatski profil `P_cand 11D` (primarno **`11D-BRg`**, sekundarna kontrola **`11D-BW`**) i koliko je dobitak posljedica **dodatnih fizičkih informacija** naspram **relativne normalizacije** (potpuna `3 × 2` matrica `B1/B2/Rel × {8D, 11D}`);
3. Koliko fizičkih razlika preživljava sažimanje u već zamrznute `8D` prototipove (`v1.1-zscore`: `KM-hard`, `KM-soft`, `FCM-soft`, bez refita i bez treniranja novih `11D` klastera) u zajedničkom standardizovanom `8D` fizičkom prostoru.

Za svaku nezavisnu SQL familiju $f$ izvršavaju se tačno **četiri stanja (`2 strategije × 2 obima`)**:

| Stanje | Fizička strategija | Obim podataka | Poređenja unutar familije |
|---|---|---|---|
| **A** | Strategija 1 (osnovna / efikasna) | `S1` (1×) | **Isti režim, 4× skaliranje:** `(A, B)` i `(C, D)` |
| **B** | Strategija 1 (osnovna / efikasna) | `S2` (4×) | |
| **C** | Strategija 2 (alternativna / opterećena) | `S1` (1×) | **Različit režim, isti obim:** `(A, C)` i `(B, D)` |
| **D** | Strategija 2 (alternativna / opterećena) | `S2` (4×) | |

### Budžet mjerenja (unaprijed zaključan)
- **Osnovni panel (4 scenarija × 3 nezavisne SQL familije × 4 stanja × 3 ponavljanja):** **48 stanja / 144 mjerena izvršenja** (Scenariji `A`, `B`, `C`, `D`).
- **Unaprijed registrovani pomoćni FDW-G5 kontrolni podpanel (Korekcija #7):** **8 stanja / 24 mjerena izvršenja** — `D-filt` (1 familija × 4 stanja za kasno GAC filtriranje $R_f/C$) i `D-fetch` (1 familija × 4 stanja za $C/(K_f S_f)$), strogo odvojen u izvještavanju od 48-stanjskog osnovnog panela.
- **Ukupno u glavnoj kampanji:** **56 stanja / 168 mjerenih izvršenja** (+ odvojeno zagrijavanje i prethodni odvojeni tehnički pilot u zasebnom direktoriju `pilot/`).

---

## 2. TPC-H-inspirisana shema (izolovane sheme `faza2_s1` i `faza2_s2`, 16 shardova po regionu)

Deterministički generisane izolovane sheme na svakom od 3 regiona (`reg_idx ∈ {0, 1, 2}` za `eu`, `us`, `apac`), uz disjunktne opsege primarnih ključeva (`off = reg_idx * 10_000_000`) kako se rezultati tri regiona nikada ne preklapaju:

| Tabela | Distribucijski ključ / kolokacija | Obim `S1` (po regionu) | Obim `S2` (4×, po regionu) | Namjena |
|---|---|---|---|---|
| `customer` | `c_custkey` (16 shardova) | `3.750` | `15.000` | Osnovna tabela kupaca (`c_mktsegment`, `c_nationkey`) |
| `orders` | `o_custkey`, kolocirana s `customer` | `30.000` (`8`/kupcu) | `120.000` (`8`/kupcu) | Narudžbe (`o_orderkey`, `o_orderdate`, `o_orderpriority`, `o_orderstatus`) |
| `lineitem` | `l_custkey`, kolocirana s `customer` | `120.000` (`4`/narudžbi, `32`/kupcu) | `480.000` (`4`/narudžbi, `32`/kupcu) | Stavke narudžbi (fizički sortirane po `l_shipdate`, B-tree indeksi na `(l_shipdate, l_discount_bp)`, `(l_receiptdate, l_shipmode_id)`, `(l_shipdate, l_partkey)`); sadrži `NOT NULL` kolonu `l_payload` (`512 B`, `STORAGE PLAIN`, nekompresibilna, bez TOAST-a) |
| `lineitem_noindex` | `l_custkey`, kolocirana s `customer` | `120.000` | `480.000` | **Bit-identični redovi i kolone kao `lineitem`**, bez ikakvih sekundarnih indeksa (Scenarij A `Seq Scan`) |
| `customer_skew`, `orders_skew`, `lineitem_skew` | **`dist_skew_key`** (16 shardova, međusobno kolocirane) | `3.750` / `30.000` / `120.000` | `15.000` / `120.000` / `480.000` | **Korekcija #6:** 100% identični poslovni atributi i join ključevi (`c_custkey`, `o_custkey`, `l_custkey`, `o_orderkey`, `l_orderkey`) kao osnovne tabele! Zasebni tehnički ključ `dist_skew_key = CASE WHEN (custkey % 10) < 8 THEN 1 ELSE 2 + (custkey % 1000) END` koncentriše 80% redova u 1 shard bez ikakve promjene poslovne semantike niti JOIN kardinalnosti |
| `part`, `supplier` | `create_reference_table` | `4.000` / `1.000` | `4.000` / `1.000` | Referentne tabele za kolocirana spajanja bez nenamjernog repartitiona |

**Napomena o denormalizaciji:** `lineitem.l_custkey` predstavlja standardnu Citus prilagodbu radi čiste kolokacije trojnog spajanja `customer ⋈ orders ⋈ lineitem`.

---

## 3. Četiri osnovna scenarija + FDW-G5 kontrolni podpanel

### Scenarij A — Strategija pristupa osnovnim podacima (`Index`/`Bitmap` vs `Seq Scan`, 3 familije × 4 stanja = 12)
- **`A1` (TPC-H Q6 obrazac):** selektivni 10-dnevni opseg `l_shipdate` (`~1%` redova) + `l_discount_bp BETWEEN 4 AND 7` + `l_quantity < 30` → regionalna agregacija po `(l_returnflag, l_shipmode_id)`.
- **`A2` (TPC-H Q12 obrazac):** selektivni 10-dnevni opseg `l_receiptdate` (`~1%` redova) + `l_shipmode_id IN (1, 2)` → regionalna agregacija po `l_shipmode_id`.
- **`A3` (TPC-H Q14 obrazac):** selektivni 10-dnevni opseg `l_shipdate` (`~1%` redova) spojen s referentnom tabelom `part` (`l_partkey = p_partkey`) → regionalna agregacija po `p_type_grp`.
- **Strategija 1 (`idx`):** čita indeksiranu tabelu `lineitem` (prirodni odabir `Index Scan` / `Bitmap Heap Scan` bez GUC hakova).
- **Strategija 2 (`seq`):** čita bit-identičnu neindeksiranu tabelu `lineitem_noindex` (garantovan `Seq Scan`).
- **Pravilo pilota:** potvrđuje isključivo (1) stvarni `Node Type` u zabilježenim worker planovima (`Index Scan`/`Bitmap Heap Scan` naspram `Seq Scan`), (2) kanonski multiset `result_sha256` = identičan, (3) $T_w = T_c = T_{\mathrm{GAC}} = 0$. Nikada se ne biraju ćelije prema `A_w/W`.

### Scenarij B — Redoslijed spajanja i međurezultatni JOIN tok (3 familije × 4 stanja = 12, Korekcija #4)
Svaka familija koristi **identične osnovne tabele i identične osnovne filtere** (stoga identične osnovne emisije $W$ i identičan regionalni izlaz $R_g$, tj. identičan $\mathrm{DRF}$!), mijenjajući isključivo **redoslijed M:N spajanja** (`customer[10% selektivno] ⋈ orders[8/kupcu] ⋈ lineitem[32/kupcu]`):
- **`B1` (TPC-H Q3 obrazac):** `customer (c_mktsegment = 1)` ⋈ `orders` ⋈ `lineitem` po `custkey` → regionalna agregacija po `(o_orderpriority, l_shipmode_id)`.
  - **Strategija 1 (`good_order`):** `(customer_sel ⋈ orders) ⋈ lineitem` — prvo spajanje selektivnog `customer` (`10%`) smanjuje međutok na `~10%` (`~96k` u `S1`, `~384k` u `S2`).
  - **Strategija 2 (`bad_order`):** `(orders ⋈ lineitem ON o_custkey = l_custkey OFFSET 0) ⋈ customer_sel` — `OFFSET 0` streaming barijera (bez materijalizacije i bez spilla!) prisiljava da se `Hash Join` `orders ⋈ lineitem` izvrši prvi, emitujući puni M:N međutok (`8 × 32 = 256` parova/kupcu → `~960k` u `S1`, `~3,84M` u `S2` — **10× veći stvarni JOIN tok** pri identičnom $W$, identičnom $R_g$ i identičnom konačnom SQL rezultatu!).
- **`B2` (TPC-H Q5 obrazac):** `customer (c_nationkey IN (1, 2))` ⋈ `orders` ⋈ `lineitem` ⋈ `supplier` (referentna) → regionalna agregacija po `(s_nationkey, l_returnflag)`. Isti kontrast redoslijeda (`(C_sel ⋈ O) ⋈ L ⋈ S` naspram `(O ⋈ L OFFSET 0) ⋈ C_sel ⋈ S`).
- **`B3` (TPC-H Q10 obrazac):** `customer (c_acctbal_grp = 1)` ⋈ `orders` ⋈ `lineitem` ⋈ `part` (referentna) → regionalna agregacija po `(c_nationkey, p_type_grp)`. Isti kontrast redoslijeda.
- **Pravilo pilota i semantika (Korekcija #4):** referentna fizička razlika utvrđuje se iz **stvarne strukture plana spajanja, poznatih generisanih kardinalnosti i stvarno izvršenih `Hash Join` emisija** ($J_{\mathrm{agg}}$). Koordinata $J_{\mathrm{agg}}/W$ tretira se kao pokazatelj agregiranog vršnog JOIN toka (a ne univerzalni detektor eksplozije; bilježi se i da $W$ kod Nested Loopa može uključivati ponovljene sken emisije). Pilot nikada ne postavlja prag nad $J_{\mathrm{agg}}/W$.

### Scenarij C — Neravnomjernost raspodjele rada među workerima (3 familije × 4 stanja = 12, Korekcija #6)
- **`C1` (TPC-H Q1 obrazac):** regionalna agregacija nad `lineitem` vs `lineitem_skew` (`GROUP BY l_returnflag, l_linestatus`).
- **`C2` (TPC-H Q3 obrazac):** kolocirano spajanje `orders ⋈ lineitem` vs `orders_skew ⋈ lineitem_skew` (uz identičan poslovni uslov `o_custkey = l_custkey AND o_orderkey = l_orderkey` + identitetski kolokacijski uslov `o.dist_skew_key = l.dist_skew_key`, koji je deterministička funkcija `custkey`-a i ne mijenja skup spojenih redova!).
- **`C3` (TPC-H Q6 obrazac):** filtrirani sken bez regionalne agregacije (`l_shipdate` opseg ~15% redova) nad `lineitem` vs `lineitem_skew`, agregiran tek na GAC-u.
- **Primarni dokaz intervencije:** stvarni raspored shardova iz `pg_dist_placement` i stvarni broj skeniranih osnovnih redova po workeru iz traga (~`50%/50%` naspram ~`90%/10%`), uz bit-identičan `result_sha256` i nulti spill.

### Scenarij D — Širina WAN / FDW prenosa (rana vs kasna projekcija, 3 familije × 4 stanja = 12, Korekcije #1 i #7)
- **`D1` (TPC-H Q1 detaljni tok → GAC `GROUP BY`):** regionalni detaljni FDW tok stavki (~`15%` redova po `l_shipdate`), agregiran na GAC-u po `(l_returnflag, l_linestatus)`.
- **`D2` (TPC-H Q6 filtrirani detaljni tok → GAC `GROUP BY`):** filtrirani `lineitem` (`l_discount_bp IN (5, 6)`), agregiran na GAC-u po `l_shipmode_id`.
- **`D3` (TPC-H Q12 spojeni detaljni tok → GAC `GROUP BY`):** kolocirano spajanje `orders ⋈ lineitem` (filtrirano na `o_orderpriority IN (1, 2)`), agregiran na GAC-u po `o_orderpriority`.
- **Strategija 1 (`early_proj`):** GAC čita uski FDW pogled `(k integer, v bigint)` i računa `WITH inc AS MATERIALIZED (SELECT k, v FROM ...) SELECT k, count(*), sum(v) FROM inc GROUP BY k`.
- **Strategija 2 (`late_proj`, identičan `result_sha256`!):** GAC čita široki FDW pogled `(k integer, v bigint, payload text)` (`payload = l_payload`, `512 B` `STORAGE PLAIN`, `NOT NULL`) kroz `WITH inc AS MATERIALIZED (SELECT k, v, payload FROM ...) SELECT k, count(payload), sum(v) FROM inc GROUP BY k`.
- **Verifikacija `Remote SQL` (Korekcija #7):** pilot obavezno čita stvarni `Remote SQL` svakog `Foreign Scan` čvora u tragu, potvrđuje da `early_proj` ne uključuje `payload` a `late_proj` prenosi `payload`, potvrđuje da su `R_g = C` identični na obje strategije (`C_drained = true`) i bilježi stvarni omjer `B` (uključujući PostgreSQL/TLS protokolski overhead — $B/R_g$ se ne poistovjećuje s čistom širinom SQL reda).

### Pomoćni FDW-G5 kontrolni podpanel (`D-filt` + `D-fetch`, 8 stanja / 24 mjerenja, Korekcija #7)
Unaprijed registrovan prije pilota kako bi se bez naknadnog uključivanja empirijski ispitale i preostale dvije FDW koordinate iz `G5_fdw`:
- **`D-filt` (4 stanja: `A, B, C, D` — udaljeno vs kasno lokalno GAC filtriranje, test za $R_f/C$):**
  - Strategija 1 (`remote_filt`): regionalni pogled sadrži `WHERE l_discount_bp = 5` (~`10%` redova) → `R_f = 0`, $R_f/C = 0{,}0$.
  - Strategija 2 (`local_filt`, identičan `result_sha256`!): regionalni pogled ne sadrži filter, a GAC primjenjuje ne-potiskiv lokalni filter direktno na `Foreign Scan` (`WHERE l_discount_bp = 5 + (clock_timestamp() IS NULL)::int`) → `Remote SQL` bez filtera, `Foreign Scan` bilježi `Rows Removed by Filter` ($R_f/C \approx 0{,}90$) pri oba obima `S1` i `S2`.
- **`D-fetch` (4 stanja: `A, B, C, D` — `fetch_size = 10000` vs `fetch_size = 50`, test za $C/(K_f S_f)$):**
  - Nad regionalno agregiranim pogledom koji vraća fiksnih ~`400` redova po regionu na oba obima `S1` i `S2` (`GROUP BY l_shipmode_id, l_returnflag, (l_partkey % 20)`):
  - Strategija 1 (`fs_10000`): strana tabela s `fetch_size '10000'` ($K_f = 1$, $C/(K_f S_f) \approx 0{,}04$).
  - Strategija 2 (`fs_50`, identičan `result_sha256`!): ista strana tabela s `fetch_size '50'` ($K_f \approx 9$, $C/(K_f S_f) \approx 0{,}89$).

---

## 4. Reprezentacije, primarni kriterij i postupanje s prototipovima

### 4.1. Upoređene reprezentacije (svi skaleri zamrznuti isključivo na `D1_dev`, `faza2_scalers_freeze.json`)

| Redak / porodica | `8D` (postojeći obuhvat) | `11D` (prošireni obuhvat) |
|---|---|---|
| Vremenska polazna | `B0_time_fdw` (5 mjera) | — |
| Apsolutne (linearne) | `B1_match_8D` (11 operanada) | **`B1_match_11D`** (14 jedinstvenih operanada: `+ B, A_w, J_agg`) |
| Logaritamske apsolutne | `B2_match_8D` (11 `log1p`) | **`B2_match_11D`** (14 `log1p` operanada) |
| **Relativni profil** | **`P_core_8D`** (`eq_coord`, `eq_group`) | **Primarni: `P_cand_11D_BRg`** (`+ B/R_g, A_w/W, J_agg/W`, `eq_coord` i `eq_group`)<br>**Sekundarna kontrola: `P_cand_11D_BW`** (`+ B/W, A_w/W, J_agg/W`) |
| **Zamrznuti `8D` prototipovi** *(Korekcija #8)* | `v1.1-zscore` (`K = 6, 12`): `KM-hard`, `KM-soft`, `FCM-soft` — **rekonstruisani u zajedničkom `8D` fizičkom prostoru**, bez refita i bez 4-ciljnog dekodera | *Nema treniranja `11D` modela!* |

Napomena o `B/R_g`: ne tvrdi se statistička ortogonalnost prema `DRF`, nego algebarsko razdvajanje $B/W = (B/R_g)/\mathrm{DRF}$ uz provjeru `C_drained = true` ($R_g = C$). Primarni skaler je `zscore` (uz `median_iqr` kao sekundarnu provjeru osjetljivosti).

### 4.2. Primarni kriterij `A–B–C–D` (Korekcija #5)
Za svaku SQL familiju $f$ i svaki region $r \in \{\mathrm{eu, us, apac}\}$ iz medijanskih kanonskih vektora (po 3 ponavljanja) četiri stanja $A, B, C, D$ provjeravaju se **sva četiri anchor-triplet poređenja**:
$$d(A, B) < d(A, C), \qquad d(B, A) < d(B, D), \qquad d(C, D) < d(C, A), \qquad d(D, C) < d(D, B).$$
- **Jednake udaljenosti (ties):** svako poređenje s $|d_{\mathrm{scale}} - d_{\mathrm{diff}}| \le 10^{-12}$ evidentira se zasebno u `n_ties` i broji strogo kao **neuspjeh (`0`)**, nikada kao `0,5` ili uspjeh.
- **Agregacija po SQL familijama:** najprije se računa stopa zadovoljenih nejednakosti unutar svake SQL familije $f$ (12 tripleta = 4 nejednakosti × 3 regiona → 1 familijska vrijednost), a zatim prosjek i raspon preko 3 nezavisne familije scenarija ($n_f = 3$). Tri ponavljanja i tri regiona nikada se ne tretiraju kao 9 ili 27 nezavisnih SQL eksperimenata.
- **Dopunske metrike:** (a) familijski i scenarijski `AUROC` parova skaliranja `{(A, B), (C, D)}` naspram parova promjene strategije `{(A, C), (B, D)}`; (b) faktor razdvajanja $\mathrm{Sep} = \mathrm{med}(d_{\mathrm{diff}}) / \mathrm{med}(d_{\mathrm{scale}})$, pri čemu se za $\mathrm{med}(d_{\mathrm{scale}}) \le 10^{-12}$ izvještava **`inf`** (ako $\mathrm{med}(d_{\mathrm{diff}}) > 10^{-12}$) odnosno **`undefined`** (ako su oba $\le 10^{-12}$) — nikada `0,0`.
- **Granica determinističkih zamrznutih `8D` prototipova:** ako dva stanja imaju identičan ulazni `8D` vektor ($d_{8D} = 0$), svaki deterministički zamrznuti `8D` model (`KM-hard`, `KM-soft`, `FCM-soft`) matematički mora dati identičan izlaz — to je granica ulazne reprezentacije, a ne nedostatak FCM-a.

---

## 5. Operativna higijena, memorijski proračun i pravila pilota (Korekcija #9)

### 5.1. Memorijski proračun za čvorove s `1.957 MiB` RAM-a (`~1.270–1.395 MiB` slobodno)
Svi čvorovi u klasteru imaju ~`2 GiB` RAM-a i defaultni `citus.max_adaptive_executor_pool_size = 16`, što pri nekontrolisanom `work_mem = 256MB` i `hash_mem_multiplier = 2` može dostići `16 × 512 MiB = 8 GiB` (OOM). Zato se za cijelu kampanju primjenjuje izračunata, sigurna konfiguracija na svježim konekcijama:
- **Svi čvorovi (10/10):** `max_parallel_workers_per_gather = 0`, `hash_mem_multiplier = 2`.
- **Regionalni koordinatori (3):** `work_mem = '64MB'`, `citus.max_adaptive_executor_pool_size = 4` (ograničava maksimalan broj istovremenih shard zadataka po workeru na 4!).
- **Workeri (6):** `work_mem = '32MB'` → najgori slučaj po workeru pri 4 istovremena zadatka × 2 aktivna hash čvora = `4 × 2 × 32 MiB × 2 = 512 MiB` (uz stvarnu veličinu hash tabele `orders` po shardu `< 1,5 MiB`, stvarna potrošnja `< 50 MiB`), ostavljajući `> 750 MiB` rezerve bez rizika od OOM-a i uz `T_w = T_c = T_GAC = 0`.
- **GAC (1):** `work_mem = '64MB'` kroz `session_settings` kontrolera.
- Efektivne postavke potvrđuju se na svježoj konekciji svakog čvora prije i poslije bloka (`block_audits.json`) te direktno iz `node_snapshots` i worker planova svakog snimljenog traga.

### 5.2. Kanonska SQL ekvivalentnost, randomizacija i pravila pilota
- **Kanonska multiset `result_sha256` ekvivalentnost:** za svaki upareni par strategija `(A, C)` i `(B, D)` svih 14 familija (12 osnovnih + 2 FDW-G5) provjerava se (a) `EXCEPT ALL` u oba smjera = `0` redova, i (b) kanonski SHA-256 sortirani tekstualni ispis tačnih `bigint`/`integer` kolona (bez `float8` zaokruživanja!).
- **Randomizacija:** budući da sve strategije koriste jednu zajedničku sigurnu memorijsku konfiguraciju (bez mijenjanja `enable_*` GUC-ova), svih **56 stanja** (strategije i obimi `S1`/`S2` zajedno) miješaju se determinističkim generatorom (`seed = 20261126`) unutar svakog od 3 ponavljanja (nakon jednog zagrijavanja po stanju).
- **Strogo odvojeni tehnički pilot (`local/live-faza2-tpch/pilot/`):**
  - Pilot izvršava po 1 ponavljanje radi provjere isključivo: (1) fizičke izvršivosti i operatora (`Index`/`Bitmap` vs `Seq`, redoslijed `Hash Join` + stvarni $J_{\mathrm{agg}}$, stvarni worker scan split iz `pg_dist_placement`/traga, stvarni `Remote SQL` i `Filter`/`K_fetch`), (2) `result_sha256` ekvivalentnosti i (3) $T_w = T_c = T_{\mathrm{GAC}} = 0$ te `C_drained = true`.
  - **Zabrana:** tokom pilota **NIKADA** se ne računaju `A–B–C–D` tripleti, AUROC, `Sep` niti udaljenosti reprezentacija, i nijedna ćelija se ne bira po povoljnosti pokazatelja.
  - **Neuspjela stanja:** svako stanje koje u pilotu ili glavnoj kampanji ne ostvari planirani mehanizam ili padne u spill eksplicitno se dokumentuje u `pilot_audit.json` / `main_audit.json`; ništa se ne zamjenjuje tiho.
- **Obnova klastera:** nakon glavne kampanje sve izolovane sheme (`faza2_s1`, `faza2_s2` na koordinatorima i `faza2_*` strane sheme na GAC-u) i role GUC postavke vraćaju se u stanje identično `before_cluster_state.json`, što potvrđuje `restoration_verified.json`.
