# Katalog ključnih SQL upita magistarskog rada

Ovaj katalog objedinjuje ključne SQL upite iz glavnog teksta rada, Priloga B i pratećih eksperimentalnih kampanja pod jedinstvenim kanonskim ključevima. Svrha kataloga jeste brza pretraga po ključu, mjestu u radu, pokrenutom fizičkom mehanizmu i baznim objektima, uz puni izvorni SQL tekst odmah ispod pregledne tabele.

## Pregledna tabela za brzu pretragu

| Ključ upita | Mjesto u radu | Režim ili mehanizam | Ključni objekti | SQL datoteka |
| --- | --- | --- | --- | --- |
| `sql:izvjestaj-11-polazni` | Pogl. 5 (Odj. 5.1, Ispis 1) | Barijera materijalizacije, spajanje i agregacija na GAC-u uz privremeni upis | `fdw_eu.events`, `fdw_us.events`, `fdw_eu.users`, `fdw_us.users` | [`01-izvjestaj-11-redova-polazni.sql`](reprezentativni-sql/01-izvjestaj-11-redova-polazni.sql) |
| `sql:izvjestaj-11-spusteni` | Pogl. 5 (Odj. 5.1 i 5.3, Ispis 1), Prilog B (Ispis 7) | Spuštanje kolociranog spajanja i parcijalne agregacije u regione | `fdw_eu.events`, `fdw_us.events`, `fdw_eu.users`, `fdw_us.users` | [`02-izvjestaj-11-redova-spusteni.sql`](reprezentativni-sql/02-izvjestaj-11-redova-spusteni.sql) |
| `sql:h4-par1-nekolocirano` | Pogl. 7 (Odj. 7.3.2, Ispis 3, Par 1), Prilog B (Ispis 8) | Nekolocirana regionalna preraspodjela skrivena iza malog FDW priliva | `fdw_eu.mr_joined_events_repartition` (`events`, `global_users`) | [`03-skriveni-rad-par1-nekolocirano.sql`](reprezentativni-sql/03-skriveni-rad-par1-nekolocirano.sql) |
| `sql:h1-raspored-worker-1` | Pogl. 7, Prilog B (Ispis 9) | Selektivni filter po ključu raspodjele i koncentracija rada na jednom workeru | `fdw_eu.users`, `fdw_us.users` | [`04-h1-raspored-worker-1.sql`](reprezentativni-sql/04-h1-raspored-worker-1.sql) |
| `sql:gac-heavy-finalization` | Pogl. 6 (režijski trošak), Prilog B (Ispis 10) | Dugi FDW tok i završno grupisanje na GAC-u uz lokalni privremeni upis | `fdw_eu.events`, `fdw_us.events`, `fdw_apac.events` | [`gac-heavy-finalization.sql`](baseline/sql/queries/gac-heavy-finalization.sql) |
| `sql:large-fdw-flow` | Pogl. 6 (režijski trošak) | Veliki FDW prenos sirovih redova kroz tri regiona uz laganu GAC agregaciju | `fdw_eu.events`, `fdw_us.events`, `fdw_apac.events` | [`large-fdw-flow.sql`](baseline/sql/queries/large-fdw-flow.sql) |
| `sql:reshuffle-join` | Pogl. 6 (režijski trošak) | Nekolocirano spajanje s velikom regionalnom preraspodjelom u EU klasteru | `fdw_eu.mr_joined_events_repartition` (`events`, `global_users`) | [`reshuffle-join.sql`](baseline/sql/queries/reshuffle-join.sql) |
| `sql:three-region-count` | Pogl. 6 i 8, Prilog B (Ispis 11) | Potpuno spuštanje filtriranja i brojanja u sva tri regiona | `fdw_eu.events`, `fdw_us.events`, `fdw_apac.events` | [`three-region-count.sql`](baseline/sql/queries/three-region-count.sql) |
| `sql:log-q01` | Pogl. 8 i 9 (logistički prenos) | Kontrolni puni sken jedne tabele po danu otpreme | `shipments` | [`q01.sql`](prenos-logistika-v1/pitanja/q01.sql) |
| `sql:log-q02` | Pogl. 8 i 9 (logistički prenos) | Selekcija prije spajanja s referentnom tarifnom tabelom | `shipments`, `tariffs` | [`q02.sql`](prenos-logistika-v1/pitanja/q02.sql) |
| `sql:log-q03` | Pogl. 8 i 9 (logistički prenos) | Kolocirano spajanje pošiljki sa skeniranjima uz poređenje dvije kolone | `shipments`, `scans` | [`q03.sql`](prenos-logistika-v1/pitanja/q03.sql) |
| `sql:log-q04` | Pogl. 8 (Ispis 5) i 9, Prilog A (Tabela 23) | Kolocirano spajanje pošiljki s rijetkim zapisima reklamacija | `shipments`, `claims` | [`q04.sql`](prenos-logistika-v1/pitanja/q04.sql) |
| `sql:log-q05` | Pogl. 8 i 9 (logistički prenos) | Anti-spajanje pošiljki bez ijedne reklamacije | `shipments`, `claims` | [`q05.sql`](prenos-logistika-v1/pitanja/q05.sql) |
| `sql:log-q06` | Pogl. 8 i 9 (logistički prenos) | Istovremeni uslov prisustva i odsustva uz referentnu tabelu tarifa | `shipments`, `tariffs`, `scans`, `claims` | [`q06.sql`](prenos-logistika-v1/pitanja/q06.sql) |
| `sql:log-q07` | Pogl. 8 i 9 (logistički prenos) | Unutrašnja agregacija po pošiljci prije spajanja s obećanim rokom | `shipments`, `scans` | [`q07.sql`](prenos-logistika-v1/pitanja/q07.sql) |
| `sql:log-q08` | Pogl. 8 i 9 (logistički prenos) | Prozorska funkcija `lag` po pošiljci uz sortiranje po koraku | `scans` | [`q08.sql`](prenos-logistika-v1/pitanja/q08.sql) |
| `sql:log-q09` | Pogl. 8 i 9 (logistički prenos) | Unutrašnje filtriranje klauzulom `HAVING` prije spajanja s pošiljkama | `shipments`, `claims` | [`q09.sql`](prenos-logistika-v1/pitanja/q09.sql) |
| `sql:log-q10` | Pogl. 8 i 9 (logistički prenos) | Prozorska funkcija `row_number` po terminalu za top 10 najtežih pošiljki | `shipments` | [`q10.sql`](prenos-logistika-v1/pitanja/q10.sql) |
| `sql:log-q11` | Pogl. 8 i 9 (logistički prenos) | Dvostepena agregacija (dnevni broj skeniranja po stanici pa sedmični maksimum) | `shipments`, `scans` | [`q11.sql`](prenos-logistika-v1/pitanja/q11.sql) |
| `sql:log-q12` | Pogl. 8 i 9 (logistički prenos) | Prozorski prosjek `avg` po terminalu uz filtriranje iznad prosjeka | `shipments` | [`q12.sql`](prenos-logistika-v1/pitanja/q12.sql) |
| `sql:h3-gac-fanin` | Pogl. 8 (H3 panel S0 do S5) | Slijevanje detaljnih redova na GAC i završno grupisanje pod WAN i obimom | `h3_makro_20261205.eu_events`, `us_events` | [`protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) |
| `sql:h3-regional-aggregate` | Pogl. 8 (H3 panel S0 do S5) | Regionalna parcijalna agregacija i minimalni FDW prenos | `h3_makro_20261205.eu_partial`, `us_partial` | [`protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) |
| `sql:h3-repartition-join` | Pogl. 8 (H3 panel S0 do S5) | Regionalna preraspodjela iza malog sažetog FDW izlaza kroz S0 do S5 | `h3_makro_20261205.eu_joined`, `us_joined` | [`protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) |
| TPC-H `Q1` do `Q22` | Pogl. 6 (Ispis 2), 8 (Ispis 6), 9 i 10 (vanjski prenos) | Standardni analitički predlošci nad tri logička regiona na SF=1 | `lineitem`, `orders`, `part`, `partsupp`, `customer`, `supplier`, `nation`, `region` | [`tpch-prenos/README.md`](tpch-prenos/README.md) |

---

## Reprezentativni upiti iz glavnog teksta i Priloga B

### `sql:izvjestaj-11-polazni`

Zajednički tabelarni izrazi s `WITH ... AS MATERIALIZED` postavljaju barijeru materijalizacije koja sprječava spuštanje spajanja i agregacije u regione. GAC zbog toga povlači stotine hiljada pojedinačnih redova iz tabela `events` i `users` preko četiri FDW grane i spaja ih lokalno. Kada radna memorija nije dovoljna, dio međurezultata zapisuje na disk. Izvorna datoteka: [`reprezentativni-sql/01-izvjestaj-11-redova-polazni.sql`](reprezentativni-sql/01-izvjestaj-11-redova-polazni.sql).

```sql
WITH events_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region, tenant_id, user_id, value
  FROM fdw_eu.events
  WHERE created_at >= :od AND mod(tenant_id, 8) = 0
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, value
  FROM fdw_us.events
  WHERE created_at >= :od AND mod(tenant_id, 8) = 0
), users_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region,
         tenant_id, user_id, user_segment, user_status
  FROM fdw_eu.users
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, user_segment, user_status
  FROM fdw_us.users
)
SELECT u.user_segment, u.user_status,
       count(*) AS events_count,
       round(sum(e.value::numeric), 6) AS total_value
FROM events_all e JOIN users_all u
  USING (source_region, tenant_id, user_id)
GROUP BY u.user_segment, u.user_status
ORDER BY total_value DESC, u.user_segment, u.user_status;
```

### `sql:izvjestaj-11-spusteni`

Druga izvedba uklanja barijere materijalizacije i spušta vremenski filter, kolocirano spajanje tabela `events` i `users` te parcijalnu agregaciju direktno u EU i US regione. FDW prenos pada sa oko 24,9 MB na 1,7 kB, a rezultat i dalje ima 11 redova. Nakon izmjene *disk spill* se javlja samo na radnim čvorovima. Izvorna datoteka: [`reprezentativni-sql/02-izvjestaj-11-redova-spusteni.sql`](reprezentativni-sql/02-izvjestaj-11-redova-spusteni.sql).

```sql
WITH regional_agg AS (
  SELECT u.user_segment, u.user_status,
         count(*) AS events_count,
         round(sum(e.value::numeric), 6) AS total_value
  FROM fdw_eu.events AS e
  JOIN fdw_eu.users AS u
    ON u.tenant_id = e.tenant_id AND u.user_id = e.user_id
  WHERE e.created_at >= :od AND mod(e.tenant_id, 8::bigint) = 0
  GROUP BY u.user_segment, u.user_status
  UNION ALL
  SELECT u.user_segment, u.user_status,
         count(*) AS events_count,
         round(sum(e.value::numeric), 6) AS total_value
  FROM fdw_us.events AS e
  JOIN fdw_us.users AS u
    ON u.tenant_id = e.tenant_id AND u.user_id = e.user_id
  WHERE e.created_at >= :od AND mod(e.tenant_id, 8::bigint) = 0
  GROUP BY u.user_segment, u.user_status
)
SELECT user_segment, user_status,
       sum(events_count)::bigint AS events_count,
       round(sum(total_value), 6) AS total_value
FROM regional_agg
GROUP BY user_segment, user_status
ORDER BY total_value DESC, user_segment, user_status;
```

### `sql:h4-par1-nekolocirano`

Pogled `mr_joined_events_repartition` u regionu EU spaja tabelu `events` (raspoređenu po `tenant_id`) s tabelom `global_users` (raspoređenom po `user_id`). Pri preraspodjeli redova nastaje 31,5 MB datoteka razmjene. GAC prima 200 redova (13,1 kB). Nakon lokalnog filtera ostaju 192 reda, a nakon grupisanja osam redova za klijenta. Izvorna datoteka: [`reprezentativni-sql/03-skriveni-rad-par1-nekolocirano.sql`](reprezentativni-sql/03-skriveni-rad-par1-nekolocirano.sql).

```sql
SELECT e.user_segment, e.user_status,
       count(*) AS events_count,
       round(sum(e.value::numeric), 6) AS total_value
FROM fdw_eu.mr_joined_events_repartition e
WHERE e.created_at >= coalesce(to_timestamp(nullif(1782864000, 0)), now())
                      - make_interval(days => 30::int)
  AND (1::bigint = 0 OR e.tenant_id = 1::bigint)
  AND mod(e.tenant_id, 1::bigint) = 0
  AND e.user_id <= 2147483647::bigint
GROUP BY e.user_segment, e.user_status
ORDER BY total_value DESC, e.user_segment, e.user_status
LIMIT 50;
```

### `sql:h1-raspored-worker-1`

Selektivni uslovi na ključu raspodjele `tenant_id` i uskim opsezima `user_id` spuštaju se do pojedinačnih shardova u EU i US regionima uz gotovo prazan FDW prenos. Zbog nejednake raspodjele redova po organizacijama, većina lokalne obrade koncentriše se na jedan fizički worker, što makro-profil bilježi padom balansa workera i rastom faktora neravnomjernosti. Izvorna datoteka: [`reprezentativni-sql/04-h1-raspored-worker-1.sql`](reprezentativni-sql/04-h1-raspored-worker-1.sql).

```sql
WITH detail AS MATERIALIZED (
  SELECT user_id FROM fdw_eu.users
  WHERE (tenant_id = 1 AND user_id BETWEEN 1 AND 15) OR (tenant_id = 2 AND user_id BETWEEN 1 AND 3)
  UNION ALL
  SELECT user_id FROM fdw_us.users
  WHERE (tenant_id = 10001 AND user_id BETWEEN 1 AND 15) OR (tenant_id = 10003 AND user_id BETWEEN 1 AND 3)
)
SELECT count(*)::bigint AS n FROM detail;
```

---

## Polazni SQL oblici za mjerenje režijskog troška

### `sql:gac-heavy-finalization`

Vremenski filteri spuštaju se u sva tri regiona, ali dvije barijere `MATERIALIZED` povlače sirove redove na GAC i tamo pokreću detaljno grupisanje po korisniku i satu. Pri niskom `work_mem` taj oblik istovremeno stvara dug niz serijskih `FETCH` dohvata i znatan privremeni upis na samom GAC-u. Izvorna datoteka: [`baseline/sql/queries/gac-heavy-finalization.sql`](baseline/sql/queries/gac-heavy-finalization.sql).

```sql
WITH events_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region, tenant_id, user_id, value, created_at
  FROM fdw_eu.events
  WHERE created_at >= timestamptz '1999-12-31 00:00:00+00'
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, value, created_at
  FROM fdw_us.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
  UNION ALL
  SELECT 'apac'::text, tenant_id, user_id, value, created_at
  FROM fdw_apac.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
), user_hour_rollup AS MATERIALIZED (
  SELECT source_region, tenant_id, user_id, date_trunc('hour', created_at) AS hour_at,
         count(*)::bigint AS event_count, sum(value::numeric) AS total_value
  FROM events_all
  GROUP BY source_region, tenant_id, user_id, date_trunc('hour', created_at)
)
SELECT count(*)::bigint AS group_count,
       sum(event_count)::bigint AS event_count,
       round(sum(total_value), 6) AS total_value
FROM user_hour_rollup;
```

### `sql:large-fdw-flow`

Barijera `MATERIALIZED` sprječava spuštanje agregacije po regionu pa kroz FDW granicu prelazi veliki broj sirovih redova iz EU, US i APAC klastera. Za razliku od prethodnog oblika, završno grupisanje na GAC-u ima samo tri izlazne grupe i služi za izolovanje troška samog FDW toka. Izvorna datoteka: [`baseline/sql/queries/large-fdw-flow.sql`](baseline/sql/queries/large-fdw-flow.sql).

```sql
WITH events_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region, tenant_id, user_id, value, created_at
  FROM fdw_eu.events
  WHERE created_at >= timestamptz '1999-12-31 00:00:00+00'
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, value, created_at
  FROM fdw_us.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
  UNION ALL
  SELECT 'apac'::text, tenant_id, user_id, value, created_at
  FROM fdw_apac.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
)
SELECT source_region,
       count(*)::bigint AS event_count,
       round(sum(value::numeric), 6) AS total_value,
       min(created_at) AS first_event_at,
       max(created_at) AS last_event_at
FROM events_all
GROUP BY source_region
ORDER BY source_region;
```

### `sql:reshuffle-join`

Upit čita pogled `fdw_eu.mr_joined_events_repartition` nad nekolociranim tabelama `events` i `global_users` preko cijelog EU skupa događaja, uz računanje jedinstvenih organizacija i ukupne vrijednosti. Time pokreće dugotrajnu regionalnu preraspodjelu i intenzivan rad unutar EU Citus klastera uz minimalan završni odgovor na GAC-u. Izvorna datoteka: [`baseline/sql/queries/reshuffle-join.sql`](baseline/sql/queries/reshuffle-join.sql).

```sql
SELECT count(*)::bigint AS joined_rows,
       count(DISTINCT tenant_id)::bigint AS tenant_count,
       round(sum(value::numeric), 6) AS total_value
FROM fdw_eu.mr_joined_events_repartition
WHERE created_at >= timestamptz '1999-12-31 00:00:00+00';
```

### `sql:three-region-count`

Filter po vremenu i brojanje redova spuštaju se potpuno u sva tri regiona pa svaka FDW grana predaje GAC-u tačno jedan zbirni red kroz jedan `FETCH` dohvat. Mrežni prenos ostaje zanemarljiv, a fizički rad potpuno ostaje unutar regionalnih klastera. Izvorna datoteka: [`baseline/sql/queries/three-region-count.sql`](baseline/sql/queries/three-region-count.sql).

```sql
SELECT sum(region_count)::bigint AS event_count
FROM (
  SELECT count(*)::bigint AS region_count FROM fdw_eu.events
  WHERE created_at >= timestamptz '1999-12-31 00:00:00+00'
  UNION ALL
  SELECT count(*)::bigint FROM fdw_us.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
  UNION ALL
  SELECT count(*)::bigint FROM fdw_apac.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
) regional_counts;
```

---

## Logistički upiti za nezavisnu provjeru prenosa (`Q01` do `Q09`)

U logističkoj shemi tabele `shipments`, `scans` i `claims` kolocirane su po ključu `shipment_id`, dok je `tariffs` referentna tabela. Za upite `Q01` do `Q06` kampanja iz istog poslovnog jezgra generiše par regionalnih pogleda `detail` (prenos sirovih parova na GAC) i `partial` (regionalno zbrajanje prije FDW granice), dok se za `Q07` do `Q09` zadržavaju unutrašnji operatori agregacije ili prozora. Potpuni opis kampanje nalazi se u [`prenos-logistika-v1/README.md`](prenos-logistika-v1/README.md).

### `sql:log-q01`

Kontrolni puni sken jedne distribuirane tabele `shipments` bez spajanja, koji u uparenim pogledima `detail` i `partial` direktno suprotstavlja detaljni FDW prenos i spuštenu regionalnu agregaciju. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q01.sql`](prenos-logistika-v1/pitanja/q01.sql).

```sql
-- Kolika je ukupna masa otpremljena po danu otpreme?
SELECT dispatch_day AS k, grams::bigint AS v FROM shipments
```

### `sql:log-q02`

Lokalna selekcija teških pošiljki (`grams > 10000`) spušta se prije kolociranog spajanja s referentnom tabelom `tariffs`, čime se testira smanjenje ulaza prije spajanja i regionalnog grupisanja. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q02.sql`](prenos-logistika-v1/pitanja/q02.sql).

```sql
-- Koliki je obračun prevoza po tarifnoj zoni za pošiljke teže od 10 kg?
SELECT t.zone AS k, s.grams::bigint * t.rate AS v
FROM shipments s JOIN tariffs t USING (depot) WHERE s.grams > 10000
```

### `sql:log-q03`

Kolocirano spajanje tabele `shipments` s višestrukim zapisima u tabeli `scans` po ključu `shipment_id` i poređenje dvije kolone povećava obim rada na workerima unutar pojedinačnih shardova. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q03.sql`](prenos-logistika-v1/pitanja/q03.sql).

```sql
-- Koliko je kontrolnih skeniranja već bilo izvan obećanog roka po prevozniku?
SELECT s.carrier AS k, 1::bigint AS v FROM shipments s JOIN scans e USING (shipment_id)
WHERE e.elapsed_hours > s.promised_hours
```

### `sql:log-q04`

Kolocirano spajanje velike tabele `shipments` s rijetkom tabelom `claims` snažno smanjuje broj izlaznih redova već na workerima, čak i prije eventualnog regionalnog zbrajanja. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q04.sql`](prenos-logistika-v1/pitanja/q04.sql).

```sql
-- Koliki je iznos obrađenih reklamacija po sedmici otpreme?
SELECT s.dispatch_day / 7 AS k, c.cents::bigint AS v
FROM shipments s JOIN claims c USING (shipment_id)
```

### `sql:log-q05`

Anti-spajanje pomoću klauzule `NOT EXISTS` zadržava veliku većinu pošiljki koje nemaju nijednu reklamaciju, pa u varijanti `detail` proizvodi visok FDW prenos naspram malog sažetka po terminalu u varijanti `partial`. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q05.sql`](prenos-logistika-v1/pitanja/q05.sql).

```sql
-- Kolika je masa po terminalu za pošiljke bez ijedne reklamacije?
SELECT s.depot AS k, s.grams::bigint AS v FROM shipments s
WHERE NOT EXISTS (SELECT 1 FROM claims c WHERE c.shipment_id = s.shipment_id)
```

### `sql:log-q06`

Kombinacija poluspajanja (`EXISTS`), anti-spajanja (`NOT EXISTS`) i spajanja s referentnom tabelom `tariffs` na svakom workeru spaja sve četiri tabele sheme prije predaje redova regionalnom koordinatoru. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q06.sql`](prenos-logistika-v1/pitanja/q06.sql).

```sql
-- Koliko pošiljki po zoni ima petu kontrolnu tačku, ali nema reklamaciju za razlog 1?
SELECT t.zone AS k, 1::bigint AS v FROM shipments s JOIN tariffs t USING (depot)
WHERE EXISTS (SELECT 1 FROM scans e WHERE e.shipment_id=s.shipment_id AND e.step=5)
  AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.shipment_id=s.shipment_id AND c.reason=1)
```

### `sql:log-q07`

Zajednički tabelarni izraz prvo računa maksimalno vrijeme skeniranja po pošiljci na shardovima, a zatim spaja dobijeni sažetak sa tabelom `shipments`, što uvodi unutrašnju agregaciju i opterećuje lokalnu memoriju workera. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q07.sql`](prenos-logistika-v1/pitanja/q07.sql).

```sql
-- Koliko sati kasne pošiljke pri posljednjem skeniranju, zbirno po prevozniku?
WITH last_scan AS (
    SELECT shipment_id, max(elapsed_hours) AS last_hour FROM scans GROUP BY shipment_id
)
SELECT carrier AS k, greatest(last_hour - promised_hours, 0)::bigint AS v
FROM shipments JOIN last_scan USING (shipment_id)
```

### `sql:log-q08`

Prozorska funkcija `lag` particionisana po `shipment_id` i sortirana po `step` pokreće lokalno sortiranje i prozorski operator na workerima, što pri smanjenom `work_mem` budžetu izaziva privremeni upis na disk. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q08.sql`](prenos-logistika-v1/pitanja/q08.sql).

```sql
-- Koliko uzastopnih obilazaka traje više od osam sati po dolaznoj stanici?
WITH gaps AS (
    SELECT station, elapsed_hours - lag(elapsed_hours) OVER
        (PARTITION BY shipment_id ORDER BY step) AS hours_between FROM scans
)
SELECT station AS k, 1::bigint AS v FROM gaps WHERE hours_between > 8
```

### `sql:log-q09`

Unutrašnje grupisanje nad tabelom `claims` s filterom `HAVING count(*) = 2` izdvaja mali podskup spornih pošiljki na shardovima prije spajanja sa tabelom `shipments`, pa FDW prenos ostaje mali i bez vanjskog spuštanja agregacije. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q09.sql`](prenos-logistika-v1/pitanja/q09.sql).

```sql
-- Koliki je iznos reklamacija po terminalu za pošiljke s oba razloga reklamacije?
WITH disputed AS (
    SELECT shipment_id, sum(cents) AS amount FROM claims
    GROUP BY shipment_id HAVING count(*) = 2
)
SELECT depot AS k, amount AS v FROM shipments JOIN disputed USING (shipment_id)
```

### `sql:log-q10`

Prozorska funkcija `row_number() OVER (PARTITION BY depot ORDER BY grams DESC, shipment_id)` sortira pošiljke po terminalu i izdvaja deset najtežih u svakom regionu, čime uvodi lokalno sortiranje i mali izlazni skup bez vanjskog spajanja. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q10.sql`](prenos-logistika-v1/pitanja/q10.sql).

```sql
-- Kolika je ukupna masa deset najtežih pošiljki po terminalu iz svakog regiona?
WITH ranked AS (
    SELECT depot, grams, row_number() OVER
        (PARTITION BY depot ORDER BY grams DESC, shipment_id) AS ranking FROM shipments
)
SELECT depot AS k, grams::bigint AS v FROM ranked WHERE ranking <= 10
```

### `sql:log-q11`

Dvostepena agregacija najprije spaja `shipments` i `scans` po pošiljci radi dnevnog broja skeniranja po stanici, a zatim izdvaja dnevni maksimum po sedmici, čime spaja kolocirani rad workera s naknadnim sažimanjem na koordinatoru. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q11.sql`](prenos-logistika-v1/pitanja/q11.sql).

```sql
-- Koliki je sedmični zbir dnevnih maksimuma broja skeniranja na jednoj stanici svakog regiona?
WITH daily AS (
    SELECT s.dispatch_day, e.station, count(*) AS hits
    FROM shipments s JOIN scans e USING (shipment_id)
    GROUP BY s.dispatch_day, e.station
), peaks AS (
    SELECT dispatch_day, max(hits) AS peak FROM daily GROUP BY dispatch_day
)
SELECT dispatch_day / 7 AS k, peak AS v FROM peaks
```

### `sql:log-q12`

Prozorska funkcija `avg(grams) OVER (PARTITION BY depot)` izračunava prosjek po terminalu nad tabelom `shipments`, a vanjski filter zadržava samo pošiljke iznad regionalnog prosjeka, čime provjerava memorijsko sortiranje i naknadno filtriranje bez spajanja. Izvorna datoteka: [`prenos-logistika-v1/pitanja/q12.sql`](prenos-logistika-v1/pitanja/q12.sql).

```sql
-- Kolika je ukupna masa po prevozniku iznad prosjeka njegovog regionalnog terminala?
WITH peer AS (
    SELECT carrier, grams, avg(grams) OVER (PARTITION BY depot) AS depot_avg FROM shipments
)
SELECT carrier AS k, grams::bigint AS v FROM peer WHERE grams > depot_avg
```

---

## Tri oblika H3 makro-panela (`S0` do `S5`)

U H3 panelu (Poglavlje 8) tri fiksna SQL oblika izvršavaju se neizmijenjena kroz šest kontrolisanih stanja: polazno stanje `S0`, dodano WAN kašnjenje `S1`, regionalnu neravnomjernost `S2`, dvostruki obim uz fiksni izlaz `S3`, dvostruki srazmjerni obim `S4` i kombinovano stanje `S5`. Kanonski jednolinijski zapisi i zaključani kriteriji nalaze se u [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json).

### `sql:h3-gac-fanin`

GAC povlači sve pojedinačne redove iz EU i US stranih tabela i grupisanje po grupi `bucket` obavlja tek na vrhu, zbog čega dodano WAN kašnjenje izravno produžava ostatak vremena izvan regionalnih planova, a dvostruki obim srazmjerno uvećava FDW prenos i upis na koordinatorima. Izvorna datoteka: [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json).

```sql
SELECT bucket,count(*)::numeric AS n,sum(value) AS total FROM (SELECT bucket,value FROM h3_makro_20261205.eu_events UNION ALL SELECT bucket,value FROM h3_makro_20261205.us_events) t GROUP BY bucket ORDER BY bucket
```

### `sql:h3-regional-aggregate`

Regionalni pogledi `eu_partial` i `us_partial` obavljaju spuštenu parcijalnu agregaciju unutar svakog Citus klastera i predaju GAC-u samo po osam odnosno šesnaest sažetih redova, pa FDW grana ostaje gotovo imuna na WAN kašnjenje dok se rast obima i regionalna neravnomjernost odražavaju na nižim nivoima makro-profila. Izvorna datoteka: [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json).

```sql
SELECT bucket,sum(n) AS n,sum(total) AS total FROM (SELECT * FROM h3_makro_20261205.eu_partial UNION ALL SELECT * FROM h3_makro_20261205.us_partial) t GROUP BY bucket ORDER BY bucket
```

### `sql:h3-repartition-join`

Regionalni pogledi `eu_joined` i `us_joined` spajaju nekolocirane tabele unutar svakog regiona i vraćaju GAC-u mali sažetak po grupi `bucket`, čime kroz svih šest stanja pokreću postojanu regionalnu preraspodjelu skrivenu iza minimalnog FDW prenosa. Izvorna datoteka: [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json).

```sql
SELECT bucket,sum(n) AS n,sum(total) AS total FROM (SELECT * FROM h3_makro_20261205.eu_joined UNION ALL SELECT * FROM h3_makro_20261205.us_joined) t GROUP BY bucket ORDER BY bucket
```

---

## Standardni TPC-H upiti (`Q1` do `Q22`)

Vanjska provjera na TPC-H SF=1 shemi obuhvata sva 22 standardna analitička predloška (`Q1` do `Q22`) nad osam tabela (`lineitem`, `orders`, `part`, `partsupp`, `customer`, `supplier`, `nation` i `region`) raspoređenih na tri logička regiona. Izvorni predlošci se deterministički generišu pomoću alata `qgen` uz zaključano sjeme i provjeravaju prema kriptografskim otiscima opisanim u [`tpch-prenos/README.md`](tpch-prenos/README.md), dok su četiri skupovna preoblikovanja za zahtjevne upite (`q2.sql`, `q17.sql`, `q20.sql` i `q21.sql`) neposredno pohranjena u [`tpch-prenos/dopuna-sf1/README.md`](tpch-prenos/dopuna-sf1/README.md).
