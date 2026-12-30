# Protokol — Verzionisani dodatak `v1.1-zscore` (prije prospektivne live faze L1–L3)

> **STATUS: `v1.1-frozen-addendum` — ZAKLJUČANO PRIJE PRIKUPLJANJA LIVE PODATAKA (`L1–L3`).**
> Originalni protokol **`v1.0-frozen`** (`PROTOCOL_SHA256SUMS`) i zamrznuti model **`model_freeze.json`** (`MODEL_FREEZE.sha256`, skaler `median_iqr`) ostaju **u potpunosti netaknuti** kao izvorni primarni artefakt.

---

## 1. Transparentna motivacija i metodološko porijeklo

1. Tokom izvršavanja offline Faze 2 nad razvojnim skupom `D1_dev`, predregistrovana `zscore` provjera osjetljivosti (`experiment_protocol.md §4.3`, `implementation_manifest.md §1.1`) otkrila je izraženu geometrijsku distorziju primarnog `median_iqr + std_fallback` skalera: ograničene `[0,1]` koordinate s malim IQR-om (`fdw_local_rej`, `IQR = 0,0323`; `ISF_W`, `IQR = 0,0386`) dobijaju **59× odnosno 44× veću kvadratnu težinu** u odnosu na koordinate koje zbog `IQR = 0` koriste `std_fallback` (`Tw/W`, `Tw_max/W`, `D_rep/W`).
2. Odluka da se `zscore` unaprijedi iz provjere osjetljivosti u **drugu, zasebno zamrznutu varijantu modela (`v1.1-zscore`)** donesena je **nakon uvida u offline rezultate nad `D1_dev` i `D2_retro_*`**, i kao takva se eksplicitno dokumentuje u tekstu rada.
3. Budući da prospektivni live podaci (**`L1–L3`**, 324 mjerenja) još nisu prikupljeni, zamrzavanje `v1.1-zscore` **isključivo nad `D1_dev`** prije pokretanja live faze omogućava potpuno poštenu prospektivnu paralelnu evaluaciju oba zamrznuta modela (`v1.0-frozen` i `v1.1-zscore`) nad **potpuno istim live tragovima**, bez dodatnog cloud troška i bez dodavanja novih algoritama ili pokazatelja.

---

## 2. Specifikacija zamrznute varijante `v1.1-zscore`

| Svojstvo | `v1.0-frozen` (izvorni, neizmijenjen) | `v1.1-zscore` (dodatni zaključani model) |
|---|---|---|
| Trening skup | Isključivo `D1_dev` (20 sem. SQL familija, 1.180 valjanih `state-path` zapisa) | **Identičan `D1_dev`** (nula podataka iz `D2_retro_*` ili live faze) |
| Reprezentacije | `P_core_8D` (+ `7D`, `9D` za ablacije) | **Identične** (`P_core_8D`, `7D`, `9D`) |
| Skaler | `median_iqr` sa `std_fallback` | **`zscore`** (sredina i standardna devijacija po koordinati iz `D1_dev`) |
| Algoritmi, sjemena, dekoder | KM / FCM (`m = 2,0`), 10 sjemena `101..110`, dominantni `q_k` | **Identični** |
| Katalog $K$ | $K \in \{2, 4, 6, 8, 12, 16\}$ | **Identičan** |
| Zamrznuti artefakt | `model_freeze.json` + `MODEL_FREEZE.sha256` | `model_freeze_v1_1_zscore.json` + `MODEL_FREEZE_V1_1.sha256` |

---

## 3. Unaprijed fiksirana pravila prospektivne H3 evaluacije (važe za oba modela: `v1.0` i `v1.1`)

Kako bi se spriječilo naknadno biranje najpovoljnije tačke $K$-krive ili neusklađenih pondera u prospektivnoj live fazi:

1. **Fiksne tačke evaluacije $K$:**
   - **Primarna kompaktna tačka:** **`K = 6`**.
   - **Sekundarna proširena tačka:** **`K = 12`**.
   - Svi H3a i H3b ishodi na `L1` i `L2` (kao i revidirana retrospektivna tabela nad `D2_retro_*`) izvještavaju se mašinski na obje fiksne tačke **`K = 6`** i **`K = 12`** (puna $K$-kriva ostaje dostupna u JSON-u).
2. **Usklađena definicija prevalencijskog baselinea (`fam_trPrev`):**
   - Prevalencijski baseline računa se s **potpuno istim ravnopravnim ponderisanjem po semantičkim SQL familijama** kao i `famBS` modela: za svaku testnu familiju računa se srednji Brier score konstantnog trening-vektora prevalencije iz `D1_dev` nad putanjama te familije, a zatim prosjek preko familija (`fam_trPrev`). Lokalna prevalencija (`fam_locPrev`) izvještava se isključivo kao dijagnostička referenca.
3. **Mašinski kriteriji prolaznosti za H3a (odvojeno za `ALL` i `KNOWN_COMBOS`):**
   - **Pravilo A (apsolutni prag):** $\mathrm{famBS}_{\mathrm{test}} \le 0{,}60 \cdot \mathrm{fam\_trPrev}$.
   - **Pravilo B (ograničena degradacija u odnosu na vlastiti `D1_dev` OOF Brier te verzije modela pri istom $(K, \text{metoda})$):** $\mathrm{famBS}_{\mathrm{test}} - \mathrm{famBS}_{\mathrm{D1\_dev\_OOF}} \le +0{,}080$.
   - **Mašinski status:** `PASS` ako vrijede **oba** pravila (A i B), `PARTIAL` ako vrijedi samo jedno, `FAIL` ako ne vrijedi nijedno. Nijedan status se ne upisuje ručno.
4. **Dvojna analitička donja granica za H3b (neviđene kombinacije mehanizama):**
   Za svaki zamrznuti katalog prototipova $Q \in [0, 1]^{K \times 4}$ i neviđenu ciljnu kombinaciju $y \in \{0, 1\}^4$ mašinski se računaju dvije donje granice:
   - **Granica tvrdog kataloga (najbolji pojedinačni prototip):**
     $$E_{\min}^{\mathrm{hard}}(y; Q) = \min_{k \in \{1,\dots,K\}} \frac{1}{4}\|q_k - y\|_2^2.$$
   - **Granica konveksnog dekodera (najbolja konveksna kombinacija u katalogu):**
     $$E_{\min}^{\mathrm{conv}}(y; Q) = \min_{v \in \Delta^{K-1}} \frac{1}{4}\|Q^\top v - y\|_2^2.$$
   Obje granice tumače se precizno kao **nereduktibilna greška konkretnog zamrznutog kataloga $Q$ i odgovarajućeg dekodera (tvrdog ili konveksnog)**, a ne kao univerzalna teorijska granica K-means ili FCM algoritma uopšte.
5. **Bez naknadnog balansiranja treninga na live podacima:** `L1` i `L2` služe isključivo kao prospektivni test zamrznutih modela `v1.0-frozen` i `v1.1-zscore`. Nakon evaluacije oba modela na 324 live mjerenja istraživački dio se zaključuje bez dodatnih krugova optimizacije radi potvrđivanja hipoteza.
