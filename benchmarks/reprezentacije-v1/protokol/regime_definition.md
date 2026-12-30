# Formalna definicija režima izvršavanja i ugovor mjerenja (`v1.0-frozen`)

> **STATUS: `v1.0-frozen` — ZAMRZNUT PROTOKOL (Faza 1).**
> Integritet datoteke zaštićen je u `PROTOCOL_SHA256SUMS`. Postojeći paket `dokazi/` i rukopis `teorija/` ostaju netaknuti; stari rezultati pogođeni prethodnom definicijom $T_c$ čuvaju se isključivo kao historijska referenca i ne koriste se kao važeći centralni dokazi u novom cjevovodu.

---

## 1. Validacija koordinatorovog obračuna $T_c$ i nazivnika $I_c$

Na **557 od 3.947** regionalnih putanja u arhivi (iz 378 izvršenja), regionalni Citus koordinator pored vanjskog plana (`regional_plan`, `nesting_level = 0`) izvršava jedan ili više unutrašnjih podplanova (`citus_internal_stage_plan`, `nesting_level = 1`).

### 1.1. Definicija $T_c$ i razdvajanje mehanizama dokaza od testova konzistentnosti

Ukupni privremeni upis regionalnog koordinatora definiše se kao zbir odvojeno sačuvanih komponenti:
$$T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}, \qquad T_{c,\mathrm{outer}} = b_{\mathrm{coord}} \cdot \mathrm{TempWritten}(\mathrm{root}_{\mathrm{reg}}), \qquad T_{c,\mathrm{internal}} = b_{\mathrm{coord}} \cdot \sum_{k=1}^{m} \mathrm{TempWritten}(\mathrm{root}_{\mathrm{int},k}).$$

Obje komponente (`T_c_outer_bytes` i `T_c_internal_bytes`) čuvaju se zasebno uz ukupno `T_c_bytes`. Ispravnost počiva na **jednoj strukturnoj analizi C instrumentacije** i **četiri empirijska testa konzistentnosti** (uz obaveznu automatsku regresijsku provjeru `verify_inventory_regression.py` prije računanja rezultata):

1. **Strukturna analiza C instrumentacije (`citracer/extensions/citracer_pg/src/hooks.c`, `fast_instrument.c`):**
   - Citus izvršava `ExecuteSubPlans` (`nesting_level = 1`, `citus_internal_stage_plan`) u svom `ExecutorRun` hooku prije nego `standard_ExecutorRun` uđe u `ExecProcNode` vanjskog korijena (`regional_plan`, `nesting_level = 0`).
   - Stek instrumentacije ima `fast_stack_depth == 0` pri ulasku u unutrašnji podplan i ponovo `fast_stack_depth == 0` pri ulasku u `ExecProcNode` vanjskog korijena. U `fast_instrument.c` (L446–454), pri `is_depth0 == true`, `exec_proc_node_common` iznova uzima svjež snimak `stack_bufusage = pgBufferUsage`, pa unutrašnji podplan i vanjski korijen mjere priraste na disjunktnim vremenskim intervalima ($t_{2k+1} < t_{\mathrm{reg},0}$).
   - Kod višestrukih `ExecutorRun` poziva (`postgres_fdw` kursor `FETCH`), `ExecuteSubPlans` materijalizuje unutrašnje podplanove jednom prije prve isporuke redova, dok se svi `FETCH` pozivi vanjskog `QueryDesc`-a kumuliraju u jedan `regional_plan` događaj na `ExecutorEnd`.
2. **Empirijska provjera jedinstvenosti unutrašnjih planova (`stage_observation_count > 1`):** `0 / 557` putanja (nema dupliranih opažanja istog podplana; provjerava se automatski u regresijskoj skripti).
3. **Empirijski test konzistentnosti `Shared Hit Blocks`:** $\mathrm{SharedHit}(\mathrm{REG}) < \max_k \mathrm{SharedHit}(\mathrm{INT}_k)$ na `557 / 557 (100,0%)` putanja (`REG = 0–18` vs `INT = 69–131`).
4. **Empirijski test konzistentnosti aditivnosti trajanja:** $(t_{\mathrm{REG}} + \sum_k t_{\mathrm{stage},k}) / t_{\mathrm{reg\_exec}}$ ima $\min = 0{,}9539$, medijan `0,9965`, $\max = 0{,}9999$ (nijednom iznad `1,0000`).

### 1.2. Opšti ugovor nazivnika $I_c$ (preko emisija $E(v)$)

Za svaki operator $v$ važe emisije $E(v) = \mathrm{ActualRows}(v) \cdot \mathrm{ActualLoops}(v)$ (uz uslov stvarnog izvršenja `Actual Loops > 0` za operatorske oznake):
- **Jednofazno zatvaranje (`direct_single_stage` ili `wrapped_single_stage`):** kada je `repartition_present = 0`, `internal_stage_count <= 1`, i svi worker zadaci su 1-na-1 upareni s jedinstvenim `worker_execution` planovima:
  $$I_c = \sum_{t=1}^{M} E(\mathrm{root}_{w,t}).$$
- **Empirijska provjera:** `worker_root Actual Loops != 1` je `0 / 1.962`, a na svih `212 / 212 (100,0%)` jednofaznih omotanih podplanova vrijedi $\sum_{t=1}^{M} E(\mathrm{root}_{w,t}) \equiv E(\mathrm{CustomScan}_{\mathrm{INT}[0]})$.
- **Strukturna neprimjenjivost (`not_applicable`):** za stvarni repartition (`241` putanja) i višestruke unutrašnje podplanove (`internal_stage_count >= 2`, `104` putanje u `mixture`), `I_c`, `Tc_over_Ic` i `U_T` nose status `not_applicable`.

### 1.3. Revizija starih eksperimentalnih skripti

Sam Citracer (`diagnostic_metrics.py:1242`, `timeline.py:1205`) već ubraja `citus_internal_stage_plan` u korijene regionalnih izjava. Problem je bio u pojedinim eksperimentalnim skriptama (`h1-feature-discovery-v2/variables.py`, `regional-paths-v1/paths.py`, `path-clustering-v2/prepare.py`, `h2-scoped-profiles-v1/prepare.py`) koje su čitale samo `regional_plan`, što je na `h1_physical` potcijenilo `T_c` za `98,6%`, na `mixture` i `topology` svelo `13–108 MiB` spilla na `0`, i izbacilo 3 od 8 `mixture` familija iz `h2-scoped-profiles-v1` (dok `h3-path-transfer-v2`, `prenos-logistika-v1`, `formula-transfer-v1` i `h1-temp-scope-v1` numerički nisu bili pogođeni).

---

## 2. Kompoziciona jedinica analize i troslojna definicija režima

Globalno izvršenje $e$ predstavlja se kompoziciono kao globalni GAC omotač $g(e)$ i skup jednoznačno identifikovanih **regionalnih izvršnih putanja** $P(e)$ (`420 / 3.947 = 10,6%` putanja pripada upitima s $>1$ FDW granom prema istom regionu):
$$\mathcal{E}(e) = \Big(g(e),\; \big\{\big(\mathrm{id}_p,\; r(p)\big) : p \in P(e)\big\}\Big), \qquad r(p) = \big(S(p),\; Q(p),\; \ell(p)\big).$$

- **Režim izvršavanja** putanje $p$ je njeno stvarno fizičko ponašanje definisano trojkom $r(p) = (S(p), Q(p), \ell(p))$.
- **Klaster (prototip)** $k \in \{1,\dots,K\}$ ili pripadnost $u(p) \in \Delta^{K-1}$ je **komprimovana prototipska aproksimacija** naučena modelom $M$ nad fizičkim vektorom $b(p)$ — nikada definicija samog režima.

### Sloj 1: Strukturna svojstva $S(p)$ i $S_{\mathrm{GAC}}(e)$

Sva svojstva izvode se isključivo iz stvarno izvršenih operatora (`Actual Loops > 0`):

- **Agregacija i prozori (`2 × 2` + zaseban `WindowAgg`):**
  - `regional_agg_present` $\in \{0, 1\}$: izvršen `Aggregate`/`Group` na workeru, `regional_plan` ili `citus_internal_stage_plan`.
  - `gac_agg_present` $\in \{0, 1\}$: izvršen `Aggregate`/`Group` na `gac_plan`.
  - `window_present` $\in \{0, 1\}$: izvršen `WindowAgg` na workeru ili regionalnom koordinatoru (odvojeno jer `WindowAgg` ne mora reducirati broj redova — npr. `18` putanja u `logistika` `Q08/Q10/Q12` i `28` putanja u `diff_loc`/`mixture`).
  - Praktična 3-stupanjska projekcija za planiranje ćelija: `agg_locus ∈ {"regional", "gac_only", "none"}`.
- **Razmjena međurezultata (4 odvojene oznake):**
  - `intermediate_exchange_present` (`293` putanje),
  - `repartition_present` (`241` putanja),
  - `broadcast_present` (`52` putanje u `mixture/derived_side_join`),
  - `exchange_type_unknown` (`0` putanja u arhivi).
- **Spajanje i prelivanje memorije:** `worker_join_present`, `worker_spill_present`, `regional_spill_present`, `multi_stage_pipeline`.
- **Jezgro od 4 glavna regionalna fizička mehanizma (za E1 i H2 primarne kriterije):**
  $$y_{\mathrm{core}}(p) = \big(\texttt{regional\_agg\_present},\; \texttt{repartition\_present},\; \texttt{worker\_spill\_present},\; \texttt{regional\_spill\_present}\big) \in \{0, 1\}^4.$$
  Mješoviti režim definiše se kao prisustvo **najmanje dva** aktivna mehanizma iz $y_{\mathrm{core}}(p)$ ($\sum_j y_{\mathrm{core},j}(p) \ge 2$), uz eksplicitnu napomenu da se radi o *koegzistenciji fizičkih mehanizama*, a ne nužno dva uska grla.
- **Globalni GAC omotač $S_{\mathrm{GAC}}(e)$:** `gac_spill_present` (`472 / 1.962` izvršenja), `gac_agg_present`, `gac_window_present`, `gac_early_stop`, `multi_branch_region`, `fdw_branch_count` — isključivo na nivou $e$, nikada ciljna oznaka pojedinačne regionalne putanje $p$.

### Sloj 2: Kontinuirani fizički intenziteti $Q(p)$ i četverostupanjska dostupnost

Status svake koordinate pripada skupu `{observed, not_applicable, undefined_zero_denominator, missing}`:
- `not_applicable` (`L`/`N_D_eff` bez repartitiona; `I_c`/`Tc_over_Ic`/`U_T` na višefaznom planu; `B/C` pri `C_drained = false`) nikad se ne miješa s `missing` niti zamjenjuje nulom u omjerima.
- `undefined_zero_denominator` (`W=0`, `R_g=0`, `C=0`, `I_c=0`, ili host `W_i=0` uz `T_{w,i}>0`) nije izgubljen podatak nego matematički nedefinisan omjer.
- **Sigurni vršni lokalni worker spill:** $q_{w,\max}(p) = \max_i(T_{w,i}) / W$ (najveći pojedinačni doprinos jednog workera u odnosu na ukupan regionalni bazni rad $W > 0$; nikada ne dijeli sa $W_i = 0$ na `1.816` repartition zadataka bez baznog skena, permutacijski je invarijantan i stabilan pri dodavanju praznih workera).
- **Tri različite fizičke mjere koordinatorovog spilla:** $T_c/W$ (primarni široko dostupan kandidat u `P_core`), $T_c/I_c$ (stvarni ulazni nazivnik za jednofazne planove u Bloku A) i $T_c/R_g$ (historijska kontrola za H1a).
- **Normalizacijski nazivnik ISF-a (za kontrolisani `H1a-1`):**
  $$A_W = (N_w - 1)\frac{W}{N_w}, \qquad W_{\mathrm{spread,abs}} = \max_i W_i - \frac{W}{N_w}, \qquad \mathrm{ISF}_W = \frac{W_{\mathrm{spread,abs}}}{A_W}.$$

### Sloj 3: Lokalnost $\ell(p)$ i razdvajanje čiste permutacije od fizičke promjene

$$\ell(p) = \big(\mathrm{region}(p),\; \mathrm{fdw\_branch\_id}(p),\; \mathrm{max\_worker\_host}(p),\; \mathrm{max\_spill\_host}(p),\; \alpha_p\big), \qquad \alpha_p = \frac{W_p}{\sum_{q \in P(e)} W_q}.$$

- **Čista permutacija** provjerava se **determinističkim preimenovanjem workera** direktno nad snimljenim podacima (tačan nulti pomak po konstrukciji za $S(p)$ i $Q(p)$).
- **Stvarne DBA intervencije pomaka lokalnosti** (uključujući `diff_loc`, gdje premještanje `work_mem`-a između workera može promijeniti i veličinu spilla, npr. `565,2 kB → 98,3 kB`, i tip operatora `HashAggregate → Sort`, te `h3_panel` `EU 50/50 → 90/10`) **ne klasifikuju se unaprijed kao čiste permutacije**, nego isključivo prema njihovom opaženom fizičkom ishodu u $S(p)$, $Q(p)$ i $\ell(p)$.

---

## 3. Revidirana semantika stanja i semantičkih SQL familija

- **Globalna stanja:** `1.030` (`1.028` sa putanjama + `2` `corpus` stanja sa `path_count = 0`; `11` heterogenih `events` stanja doprinosi dvjema ćelijama).
- **Aditivna jedinica matrice (`state-path`):** tačno **`1.963`** (`1.891` `events` + `72` `logistika`).
- **Stvarne semantičke SQL familije (`semantic_sql_family`):** `82` `(campaign, question_id)` zapisa (odn. `76` po `(schema, question_id)`) sažeto na **54 jedinstvene semantičke definicije**: `42` na `events` (`corpus` 14, `mixture` 8, `topology` 11, `h1_physical` 4, `formula` 2, `h3_panel` 2, `h1_macro` 1; `regime_sig_blind ⊂ corpus`, `diff_loc ⊂ mixture`) + **`12`** na `logistika` (`Q01–Q12`).
