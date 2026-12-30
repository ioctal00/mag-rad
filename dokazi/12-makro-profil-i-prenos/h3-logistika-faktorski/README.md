# Faktorski H3 panel na nezavisnoj logističkoj shemi (`h3-logistika-faktorski`)

Prospektivna kampanja od **348 potpunih tragova** (`258` mjerenih izvršenja, `86` zagrijavanja i `4` završne povratne kontrole na `L0`) na nezavisnoj shemi praćenja pošiljki (EU + US + GAC, 7 čvorova, PostgreSQL 18.4, Citus 14.0-1), izvedena 8. decembra 2026.

## Dizajn
- **16 SQL oblika:** `Q01`–`Q06` u obje realizacije (`detail` i `partial` = 12), složeni analitički upiti `Q07`–`Q09` (`detail` = 3) te nekolocirano spajanje `Q13_repart` (`shipments` $\bowtie$ `depot_audit` po `depot`, `D_rep > 0`).
- **6 kontrolisanih stanja (`L0`–`L5`):**
  - `L0`: `125.000` pošiljki (`437.500` skeniranja), EU 50% / US 50%, 0 ms
  - `L1`: `125.000` pošiljki, EU 90% / US 10%, 0 ms (identičan globalni SQL odgovor kao `L0` na svih 16 upita)
  - `L2`: `250.000` pošiljki (`875.000` skeniranja), EU 50% / US 50%, 0 ms
  - `L3`: `500.000` pošiljki (`1.750.000` skeniranja), EU 50% / US 50%, 0 ms
  - `L4`: `250.000` pošiljki, EU 90% / US 10%, 0 ms (identičan globalni SQL odgovor kao `L2` na svih 16 upita)
  - `L5`: `250.000` pošiljki, EU 90% / US 10%, WAN `+60 ms` (6 upita: `q01_detail`, `q01_partial`, `q03_detail`, `q03_partial`, `q09_detail`, `q13_repart`; identičan odgovor kao `L2`)

## Ključni ishodi (`70` poređenja prema `L0` i jednofaktorski prelazi)
- **Potpunost i tačnost:** `258` mjerenih izvršenja (`348` ukupno sa zagrijavanjima i povratnim kontrolama), `0` izgubljenih događaja (`queue_loss = 0`), `100%` valjan vremenski budžet (`time_valid = true`), `100%` podudaranje s nezavisnim Python proračunom (`oracle`).
- **Jednofaktorski opstanak punog režima (susjedni parovi):**
  - WAN `+60 ms` (`L4 → L5`): **`6/6`** (Porodice 1–5 identične)
  - Regionalni udio `90/10` na `1×` (`L0 → L1`): **`14/16`**
  - Obim `2×` (`L0 → L2`): **`14/16`**
  - Obim `4×` (`L0 → L3`): **`8/16`**
  - Regionalni udio `90/10` na `2×` (`L2 → L4`): **`8/16`**
- **Anatomija `70` poređenja prema `L0`:** isti operatori u **`67/70` (`95,7%`)**, puni režim u **`48/70` (`68,6%`)**. Od `22` pomaka, **`19`** čine promjene sloja *disk spilla* pri istim operatorima (vidljive u Porodici 5), **`2`** (`q07_detail` `L4`, `q09_detail` `L3`) promjene operatora i sloja *disk spilla* (vidljive u Porodici 5), a **`1`** (`q07_detail` `L1`, `10%` US grana) promjena operatora unutar RAM-a bez novog *disk spilla* (vidljiva samo u izvršenom planu $\mathcal{O}(T)$). Po kriteriju iz Odjeljka 8.1 provjera uspijeva u **`69/70`** poređenja.
- **Monotonost i regionalna lokalnost:** skup slojeva *disk spilla* monoton je po obimu ($1\times \subseteq 2\times \subseteq 4\times$) za **`15/16`** upita (jedini izuzetak je `q09_detail` s promjenom operatora u `L3`), a pri promjeni udjela novi *disk spill* javlja se u rastućem regionu u **`8/9`** slučajeva (izuzetak `q07_detail` `L4` uz promjenu operatora).
- **Regionalni udio pokreće *disk spill* pri istom globalnom obimu (`L2` naspram `L4`):** koncentrisanje 90% pošiljki u EU na `250.000` redova gura samo EU workere preko praga `64 kB` na `q04`–`q06` (`T_w` EU: `0 → 579–604` bloka, US: `0`), dok na `q03` US pada s `1.916` na `0`, a EU raste s `1.897` na `3.981` bloka.
- **Nekolocirano spajanje (`q13_repart`):** `D_rep` skalira `2,28 → 4,53 → 9,03 MB` (`1× → 2× → 4×`) uz `B < 2 kB` (`K_f = 2`), potvrđujući H3 i H4 na logističkoj shemi.
- **Trostruka interakcija (`L5`):** Porodice 1–5 su identične s `L4`; `t_ost` skače na `21,43 s` (`q01_detail`, EU `19,18 s`, US `2,25 s`) i `16,40 s` (`q03_detail`), dok na `partial` i `q13_repart` ostaje `0,25–0,26 s`.
- **Zauzeće diska kontrolera (nakon optimizacije):** svih 348 snimaka ukupno zauzima tek `374,4 MB` (medijan `0,87 MB` za standardne upite i `3,67 MB` za `q13_repart`), uz povratak slobodnog prostora na `eu-analytics-1` (`4.407 → 4.407 MB`).
