# Manifest prospektivnih live panela L1–L3 (`v1.0-frozen`)

> **STATUS: `v1.0-frozen` — ZAMRZNUT PLANSKI BUDŽET (324 mjerenja / 108 stanja + 108 zagrijavanja; tehnički piloti odvojeni).**
> Cloud infrastruktura se NE pokreće dok se ne završe Faze 2–3 (offline razvoj na `D1_dev` i zaključavanje `model_freeze.json`). Napomena: 324 mjerenja predstavljaju planski budžet za kontrolisanu pokrivenost ćelija, a ne statistički proračun potrebne veličine uzorka.

---

## 1. Ukupni pregled i pravilo odvojenog tehničkog pilota

| Panel | Uloga u protokolu | Jedinstvenih stanja | Ponavljanja | Mjerenih izvršenja | Zagrijavanja | Status u odluci H3 |
|---|---|---:|---:|---:|---:|---|
| **`L1`** (`events`) | **H3b** kompozicionalna generalizacija (`rep=1 ∧ reg_agg=1`) + **H3a** popuna tankih ćelija | 20 | 3 | **60** | 20 | Prospektivni H3b / H3a test |
| **`L2`** (`logistika`) | **Najveći prioritet:** prenos na drugu domenu s novim izvršenjima, mehanizmima i punim kontrolama | 48 | 3 | **144** | 48 | Prospektivni H3a / H3b domenski test |
| **`L3`** (`events` + `logistika`) | **Dopunska operativna studija:** 8 memorijskih krivih iz 4 familije (`6` worker + `2` koordinator) | 40 | 3 | **120** | 40 | **Dopunska operativna studija** (nije obavezan uslov potvrde H3) |
| **UKUPNO** | — | **108** | **3** | **324** | **108** | **Ukupno s zagrijavanjima: 432** |

- **Strogo odvojen tehnički pilot:** izvršava se prije glavnih mjerenja (1 ponavljanje po novom SQL-u u posebnom direktoriju `pilot/`, van evaluacije) isključivo radi provjere Citus podrške, fizičke ostvarivosti mehanizama (`repartition`, `worker_spill`, `ISF_W >= 0,35`, djelimični spill u srednjim koracima `L3`), ispravnog bilježenja efektivnog `work_mem`-a u `target_backends` i SHA-256 jednakosti uparenih rezultata. Na pilot podacima **nikada** se ne evaluira zamrznuti model $M^*$ niti se biraju ćelije povoljne za FCM.

---

## 2. Panel L1 — `events` shema (20 stanja = 60 mjerenih)

Topologija `r3w2` (3 regiona × 2 workera, 32 sharda/region, `fetch_size = 1000`, `WAN = 0 ms`, paralelizam isključen, `GAC work_mem = 64 MiB`):

| Podpanel | Ciljna ćelija `(rep, reg_agg, gac_agg, w_spill)` | SQL familije (nove definicije van `D1_dev`) | Kontrolisani faktori | Stanja | Mjerenja | Uloga |
|---|---|---|---|---:|---:|---|
| **`L1a`** | `(1, 1, 1, 0)` — prazna u cijeloj arhivi (`0`) | 3 nove nekolocirane join + reg. `GROUP BY` familije (`E_rep_agg_1..3`) | 2 obima (`S1, S2`) × `reg=64M, wrk=64M` | 6 | **18** | **H3b** kompozicionalna generalizacija (uz analitičku granicu $E_{\min}$) |
| **`L1b`** | `(1, 1, 1, 1)` — `0` u `D1_dev` | Iste 3 familije (`E_rep_agg_1..3`) | 2 obima (`S1, S2`) × `reg=64M, wrk=64K` | 6 | **18** | **H3b** kompozicionalna generalizacija + upareni `L1a↔L1b` `w_spill 0↔1` parovi |
| **`L1c`** | `(1, 0, 1, 0)` i `(1, 0, 0, 0)` | 2 nove nekolocirane join familije (`E_rep_gac_1..2`), po 2 ruke (`gac_only`, `none`) | `reg=64M, wrk=64M` | 4 | **12** | **H3a** (poznati režimi s oskudnom pokrivenošću) |
| **`L1d`** | `(0, 0, 1, 1)` i `(0, 0, 0, 1)` | 2 nove kolocirane familije (`E_col_sp_1..2`), po 2 ruke (`gac_only`, `none`) | `reg=64M, wrk=64K` | 4 | **12** | **H3a** (kolocirani worker spill bez regionalne agregacije) |

Rezultati na `L1a + L1b` (**H3b**) uvijek se izvještavaju odvojeno od `L1c + L1d` (**H3a**).

---

## 3. Panel L2 — `logistika` shema (48 stanja = 144 mjerenih, NAJVEĆI PRIORITET)

Opisuje se precizno kao **prenos na drugu domenu (`logistika`) s novim, prethodno neviđenim izvršenjima i mehanizmima**. Uz 4 bazne tabele dodaju se nekolocirana tabela `otpreme_prevoznik` + kolocirani parnjak `otpreme_coloc`, te iskrivljena kopija `posiljke_skew` ($\mathrm{ISF}_W \ge 0{,}35$) + ravnomjerni parnjak `posiljke_unif` ($\mathrm{ISF}_W < 0{,}05$):

| Podpanel | Tačne SQL realizacije | Kontrolisani faktori | Stanja | Mjerenja | Cilj i kontrole |
|---|---|---|---:|---:|---|
| **`L2a`** | **6 realizacija** iz 4 familije: `LQ1_partial`, `LQ1_detail`, `LQ2_partial`, `LQ2_detail`, `LQ3_raw_sort` (`none`), `LQ4_window` (`WindowAgg`) | × **3 budžeta**: `(reg=64M, wrk=64M)`, `(reg=64M, wrk=64K)`, `(reg=64K, wrk=64M)` | 18 | **54** | Izolovan worker spill, izolovan regionalni spill, sva 3 `agg_locus` + `WindowAgg` |
| **`L2b`** | **8 realizacija** iz 2 join familije (`LQ5`, `LQ6`): `2` distribucije (`repartition` vs `colocated` kontrola) × `2` agregacije (`regional` vs `gac_only`) | × **2 budžeta**: `(reg=64M, wrk=64M)` vs `(reg=64M, wrk=64K)` | 16 | **48** | Čisti `colocated ↔ repartition` parovi + **H3b** na drugoj shemi + koegzistencija |
| **`L2c`** | **4 realizacije** iz 2 familije (`LQ1_partial`, `LQ2_detail`): `posiljke_skew` vs `posiljke_unif` (ravnomjerna kontrola) | × **2 budžeta**: `(reg=64M, wrk=64M)` vs `(reg=64M, wrk=64K)` | 8 | **24** | Čisti `uniform ↔ high_skew` parovi + koegzistencija `high_skew + worker_spill` |
| **`L2d`** | **3 realizacije** (`LQ1_partial`, `LQ1_detail`, `LQ5_repartition`) | **Fiksiranih 6 dodatnih stanja (bez alternative):** **3× skaliranje `4×`** (`WAN=0`, 9 mjerenja) + **3× `WAN = 40 ms`** (bazni obim, 9 mjerenja). *Bez kombinovanja WAN-a i EU/US pomaka!* | 6 | **18** | Čisti `P2` i `P4` testovi skale i WAN-a na drugoj shemi |

---

## 4. Panel L3 — Dopunska operativna studija memorijskog odziva (40 stanja = 120 mjerenih)

**Formalni status:** `L3` je **dopunska operativna studija** (ne obavezan kriterij potvrde H3), jer 120 mjerenja daje **8 memorijskih krivih iz 4 SQL familije**, podijeljenih po sloju intervencije:

| Sloj `work_mem` intervencije | Familije i fiksirani ostali slojevi | Obimi × 5 koraka (`64K→256K→1M→4M→16M`) | Krivih | Stanja (mjerenja) | Analiza |
|---|---|---|---:|---:|---|
| **Samo `worker work_mem`** | `M1` (`events` worker agg), `M3` (`events` repartition+spill), `M4` (`logistika` worker spill); fiksno `GAC=64M, reg=64M` | 3 familije × 2 obima × 5 koraka | **6** | 30 (90) | Model-free Spearmanova korelacija udaljenosti početnih profila (na `64K`) s udaljenošću naknadnih krivih fizičkog odziva (vs baseline početnog spilla + tipa operatora), uz jasnu ogradu o veličini uzorka (`6` krivih / `15` parova) |
| **Samo `regional coord work_mem`** | `M2` (`events` koordinatorov spill uklj. `citus_internal_stage_plan`); fiksno `GAC=64M, wrk=64M` | 1 familija × 2 obima × 5 koraka | **2** | 10 (30) | **Isključivo deskriptivna analiza** (2 krive daju samo 1 međusobnu udaljenost; bez korelacije!) |

### Definicija mjere fizičkog i vremenskog odziva (bez proizvoljnog $\epsilon$)

Za svaki korak $b \in \{256\,\mathrm{KiB}, 1\,\mathrm{MiB}, 4\,\mathrm{MiB}, 16\,\mathrm{MiB}\}$ u odnosu na početni budžet $b_0 = 64\,\mathrm{KiB}$, fizički odziv za svaku količinu rada $T \in \{T_w, T_c\}$ računa se ograničenom **simetričnom relativnom promjenom**:
$$\delta(T_b, T_0) = \begin{cases} \dfrac{T_b - T_0}{T_b + T_0}, & T_b + T_0 > 0, \\[6pt] 0, & T_b = T_0 = 0, \end{cases} \qquad \delta \in [-1, 1].$$
Vremenski odziv $\delta(t_{\mathrm{reg},b}, t_{\mathrm{reg},0})$ izvještava se **strogo odvojeno** od fizičkog rada. Ne postavlja se vještački uslov monotonosti FCM pripadnosti kroz korake budžeta.
