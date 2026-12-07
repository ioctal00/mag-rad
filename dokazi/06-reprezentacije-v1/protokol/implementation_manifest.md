# Implementacijski manifest offline cjevovoda (`v1.0-frozen`)

> **STATUS: `v1.0-frozen` — ZAMRZNUTA IMPLEMENTACIJSKA PRAVILA (Faza 1).**
> Ovaj dokument zatvara sve preostale numeričke i proceduralne detalje kako bi pokretanje H1, H2 i H3 nad istim podacima bilo deterministički ponovljivo bez skrivenih izbora.

---

## 1. Skaliranje, transformacije i rubni slučajevi

1. **Predtransformacija:**
   - Za nenegativne desno-asimetrične omjere (`DRF`, `Tw_over_W`, `Tw_max_over_W`, `Tc_over_W`, `Tc_over_Ic`, `Tr_over_Rg`, `D_rep_over_W`, `B_over_W`, `B_over_C`, `fdw_visit_cap`) primjenjuje se $\tilde{x} = \log(1 + x)$.
   - Ograničene mjere u $[0, 1]$ (`ISF_W`, `fdw_local_rej`, `U_T`, `L`) ostaju na linearnoj skali (osim u `B2_match` gdje se na sve apsolutne operande primjenjuje $\log(1 + \cdot)$).
2. **Primarna funkcija skaliranja (fitted strogo unutar trening folda):**
   - **Robusna standardizacija (`median_iqr`):** za svaku koordinatu $j$ na trening skupu izračunati medijan $m_j$ i interkvartilni raspon $\mathrm{IQR}_j = Q_{75,j} - Q_{25,j}$.
   - **Fallback za rijetke / nulto-IQR koordinate:** ako je $\mathrm{IQR}_j < 10^{-12}$ (npr. `D_rep_over_W` ili `Tw_over_W` kada je $>75\%$ trening putanja jednako `0`), kao razmjera se koristi standardna devijacija trening folda $\sigma_j$.
   - **Konstantna koordinata na trening foldu:** ako je $\sigma_j < 10^{-12}$ (potpuno konstantna koordinata u trening foldu), transformisana koordinata se postavlja na `0.0` bez dijeljenja nulom, a fold se evidentira u `scaler_audit` logu.
   - **Provjera osjetljivosti:** standardna `z-score` (`(x - mean) / std`, isti tretman za $\sigma_j < 10^{-12}$) pokreće se kao sekundarna provjera osjetljivosti na H1 i H2.
3. **Klasterovanje (`KM` i `FCM`) — deterministička pravila:**
   - **Seedovi:** tačno 10 fiksnih determinističkih seedova `{101, 102, 103, 104, 105, 106, 107, 108, 109, 110}` po foldu i metodi; odabira se rješenje s minimalnom nenadziranom ciljnom funkcijom trening folda ($J_{\mathrm{KM}}$ odn. $J_{\mathrm{FCM}, m}$), bez ikakvog uvida u test ili oznake.
   - **Kanonski redoslijed centara:** nakon konvergencije centri se sortiraju leksikografski po koordinatama $(c_{k,1}, c_{k,2}, \dots)$ radi determinističkog indeksiranja i razrješavanja jednakih udaljenosti.
   - **Nulta udaljenost ($\|z - c_k\|_2 < 10^{-12}$):** ako je tačka podudarna sa skupom centara $T = \{k : \|z - c_k\|_2 < 10^{-12}\}$, dodjeljuje se $u_k(z) = 1/|T|$ za $k \in T$ i $0$ inače (nula dijeljenja nulom).
   - **Jednake udaljenosti (`argmax` / `argmin` tie-break):** deterministički najniži kanonski indeks centra $k$.
   - **Prazni dominantni klasteri pri procjeni $q_k$:**
     - Za `KM`: pri izboru između 10 seedova prioritet imaju rješenja bez praznih klastera; ako i dalje postoji prazan klaster, $q_k$ se inicijalizuje oznakom najbližeg trening uzorka i bilježi zastavica `empty_dominant_fallback = true`.
     - Za `FCM`: ako klaster $k$ ima `0` dominantnih trening uzoraka (moguće pri većem $K$ usljed *center shrinkage*-a), $q_k$ se računa ponderisanim prosjekom preko trening pripadnosti $q_k = \frac{\sum_i u_{ik} y_i}{\sum_i u_{ik}}$ i eksplicitno bilježi `empty_dominant_fallback = true` (tačan broj praznih dominantnih klastera za svako $K$ ulazi u izvještaj kao dijagnostika FCM geometrije!).
   - **Konvergencija FCM-a:** `max_iter = 300`, tolerancija $\max_k \|c_k^{(t)} - c_k^{(t-1)}\|_2 < 10^{-7}$, inicijalizacija determinističkim k-means++ / Dirichlet pripadnostima iz datog seeda.

---

## 2. Pravilo izbora reprezentacije unutar folda i ponderisanje SQL familija

1. **Jedinica ponderisanja (ravnopravne semantičke SQL familije):**
   - Sva ponavljanja istog `state-path`-a prvo se agregiraju u jedan `state-path` profil (medijan po koordinati, većinska diskretna oznaka — već verifikovano `99,85%` stabilno).
   - Zatim se metrika prosječi po stanjima unutar svake **`semantic_sql_family`**, a konačna ocjena i blok-bootstrap 95% CI (2.000 uzorkovanja sa zamjenom po familijama, fiksni seed `2026`) daju **jednaku težinu svakoj semantičkoj SQL familiji** (da `dba_local_memory_topk` sa 120 stanja ne nadglasa `tenant_tier_daily_join` sa 4 stanja).
   - Uz ravnopravni prosjek po familijama uvijek se kao sekundarna kolona navodi i neponderisani `state-path` prosjek radi pune transparentnosti.
2. **Pravilo izbora pobjedničke reprezentacije unutar unutrašnjeg folda (ugniježđena CV na `D1_dev`):**
   - Kandidati u `H1a-2`: `P_core 8D` (primarni referentni), `P_core 7D` (bez `D_rep/W`), `P_core 9D` (`+ B/W`).
   - Pravilo izbora unutar unutrašnjeg folda: izaberi kandidata s najvećim porodično-ponderisanim **`P2 vs P3` AUROC**-om; ako je razlika u odnosu na osnovni `P_core 8D` manja od `0,005`, zadrži jednostavniji primarni **`P_core 8D`** (parsimonija).
   - Pored ugniježđenog izbora, H2 se eksplicitno izvještava za fiksirani `P_core 8D` i za `P_core 7D` (radi jasnog odvajanja kompresije vs posrednog dekodiranja repartitiona).
3. **Postupanje s nedovoljno podržanim ćelijama:**
   - Za svaku ćeliju i podskup izvještavaju se tačni brojevi `(n_state_paths, n_states, n_semantic_families)`.
   - Ćelija sa `< 2` semantičke SQL familije ili `< 5` `state-path` jedinica označava se zastavicom **`insufficient_support`**: prikazuje se deskriptivno, ali se **isključuje** iz formalnih inferencijalnih testova i intervala pouzdanosti po ćeliji.

---

## 3. Poravnanje regionalnih putanja između kontrolisanih izvršenja (`pair_manifest`)

Za svaki kontrolisani par izvršenja $(e_a, e_b)$ iz `pair_manifest.csv` potrebno je jednoznačno upariti regionalne putanje $p \in P(e_a)$ i $q \in P(e_b)$ za E1 udaljenosti:

1. **Jednaka topologija i jednak broj grana po regionu (`|P_r(e_a)| == |P_r(e_b)|`, npr. `corpus`, `h1_physical`, `formula`, `h3_panel`, `logistika`, `mixture`, `diff_loc`, `topology r3w2 ↔ r3w6`):**
   - Putanje se poravnavaju **unutar istog regiona $r$** sortirane deterministički po `fdw_branch_id` (odn. rednom broju grane u regionu `branch_ordinal = 0, 1, ...`).
   - Za parove ponavljanja (`P1`) i kontrolisane env/intervencija parove (`P2`, `P3`, `P4`), udaljenost para na nivou putanje je $d(z(p_i), z(q_i))$ za svaki upareni par $(p_i, q_i)$.
2. **Promjena broja regiona (`topology r3w2 ↔ r4w2`, 3 → 4 regiona):**
   - Zajednički regioni `{eu, us, apac}` poravnavaju se direktno po `(region, branch_ordinal)` kao primarni upareni skup (`shared_regions`), dok se novi 4. region (`r4`) ocjenjuje preko (a) udaljenosti do odgovarajuće regionalne distribucije/medijana istog upita u `r3w2` i (b) zamrznute H3 evaluacije nad svim putanjama u `r4w2` (uključujući `r4`).
3. **Različit broj grana u istom regionu (npr. `repeated-eu-fdw-branches` vs `shared-eu-fdw-branch`, ili intervencija koja uklanja suvišnu FDW granu):**
   - Takav par se evidentira kao `branch_count_changed` (nije 1-na-1 putanjski par) i ocjenjuje se preko Chamfer/Hausdorff udaljenosti između skupova putanja unutar regiona, odvojeno od glavnih 1-na-1 `P2 vs P3` parova.

---

## 4. Rešavanje analitičke donje granice $E_{\min}(y;\, Q_{\mathrm{train}})$ za H3b

Za svaku ciljanu kombinaciju $y \in \{0, 1\}^4$ i naučenu matricu semantičkih profila $Q \in [0, 1]^{K \times 4}$:
$$E_{\min}(y;\, Q) = \min_{v \in \Delta^{K-1}} \frac{1}{4} \| Q^\top v - y \|_2^2$$
rješava se egzaktno projekcionim gradijentnim spustom na simpleks $\Delta^{K-1}$ (Duchi et al. 2008 projekcija na $\Delta^{K-1}$, `tol = 1e-12`, uz provjeru KKT optimalnosti $\max_k (-\nabla_k) - (-v^\top \nabla) < 10^{-9}$). Rezultat je jedinstven i globalno optimalan jer je funkcija konveksna nad kompaktnim simpleksom.
