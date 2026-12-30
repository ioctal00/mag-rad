# Skupovi podataka i generatori (`datasets/`)

Ovaj direktorij objedinjuje generatore, SQL sheme i verzionisane YAML profile za sva tri skupa podataka korištena u magistarskom radu, bez skladištenja višegigabajtnih kopija baza. Za pregled svih SQL upita izvršavanih nad ovim shemama pogledati [katalog SQL upita](../benchmarks/KATALOG-UPITA.md), a za snalaženje među zabilježenim izvršenjima [katalog izvršenja](katalog-izvrsenja/README.md).

## Pregled shema, tabela i pogleda u radu

| Skup podataka | Ključne tabele i pogledi | Uloga u radu | Primarni izvori |
| --- | --- | --- | --- |
| Sintetička regionalna shema | `tenants`, `events`, `users`, `global_users`, FDW pogled `mr_joined_events_repartition` | Razvojni korpus, kontrolisani parovi kolociranih i nekolociranih spajanja, analiza skrivenog rada i grupisanje režima | [`citus-datagen/`](citus-datagen/README.md), [`profiles/corpus/`](profiles/corpus/), [`benchmarks/reprezentativni-sql/`](../benchmarks/reprezentativni-sql/README.md) |
| Vanjska logistička shema | `shipments`, `scans`, `claims`, `tariffs` (te u troregionalnoj seriji `otpreme_coloc`, `otpreme_prevoznik`, `posiljke_skew`, `posiljke_unif`) | Nezavisna provjera prenosa na novu domensku shemu u dva regiona (`Q01` do `Q12`) i tri regiona (`LQ1` do `LQ6`) | [`benchmarks/prenos-logistika-v1/regional.sql`](../benchmarks/prenos-logistika-v1/regional.sql), [`benchmarks/reprezentacije-v1/live/setup_and_pilot.py`](../benchmarks/reprezentacije-v1/live/setup_and_pilot.py) |
| Standardni `TPC-H` (SF=1) | `region`, `nation`, `supplier`, `customer`, `part`, `partsupp`, `orders`, `lineitem` | Prenos nad standardnim analitičkim opterećenjem `Q1` do `Q22` i nezavisna provjera mrežnog prometa | [`benchmarks/tpch-prenos/README.md`](../benchmarks/tpch-prenos/README.md), [`benchmarks/tpch-prenos/load.py`](../benchmarks/tpch-prenos/load.py) |

## 1. Sintetička regionalna shema (`events`, `users`, `tenants`, `global_users` i `mr_joined_events_repartition`)

Osnovna shema sastoji se od referentne tabele `tenants`, tabele činjenica `events` distribuirane po `tenant_id`, dimenzione tabele `users` kolocirane sa `events` po `tenant_id` te dodatne dimenzione tabele `global_users` distribuirane po `user_id` radi kontrolisanog ispitivanja nekolociranih spajanja. Na regionalnim koordinatorima definiše se i pogled `mr_joined_events_repartition` (izložen globalnom analitičkom čvoru putem `postgres_fdw`, na primjer kao `fdw_eu.mr_joined_events_repartition`) koji spaja `events` i `global_users` i pokreće regionalnu preraspodjelu.

- **[`citus-datagen/`](citus-datagen/README.md):** deterministički Python i C++ generator i učitavač za Citus (`main.py`, `src/datagen/`, `sql/minimal_schema.sql`, `tools/cpp/citus_datagen.cpp`, `bin/load`, `bin/reset-and-load`, `.env.example` i osnovni profili u `citus-datagen/profiles/`). Izvorna revizija uvoza je `cacbfdd`.
- **[`profiles/corpus/`](profiles/corpus/):** 41 verzionisani YAML profil regionalnih eksperimentalnih raspodjela (`geo-*`, `pilot-*`, `n3-*`, `raw-*`, `domain-validation-*`) koji zadaju opsege tenanata, veličinu tabela, omjere globalne dimenzije `global_users`, neravnomjernost (`hot_tenants`) i vremenski oslonac (`base_time_unix`).

### Brza lokalna proba (bez baze)

```sh
(
  cd datasets/citus-datagen
  OUT=$(mktemp -d)
  DATAGEN_REGION=eu DATAGEN_TENANT_START=1 DATAGEN_TENANT_END=3 DATAGEN_TENANT_RANGES='' \
  DATAGEN_USERS_PER_TENANT=2 DATAGEN_EVENTS_PER_TENANT=5 DATAGEN_ENABLE_GLOBAL_USERS=true \
  DATAGEN_RANDOM_SEED=42 DATAGEN_BASE_TIME_UNIX=1704067200 DATAGEN_OUTPUT_DIR="$OUT" \
    uv run --locked python main.py generate
  wc -l "$OUT"/*.csv
)
```

Očekivani izlaz obuhvata 3 tenanta, 6 korisnika u tabeli `users`, 6 korisnika u tabeli `global_users` i 15 događaja u tabeli `events`, pri čemu svaka CSV datoteka ima jedan dodatni red zaglavlja. Detaljne upute za učitavanje na regionalni Citus koordinator (`bin/load`, `bin/reset-and-load`) i provjeru kolokacije i raspodjele shardova nalaze se u [`citus-datagen/README.md`](citus-datagen/README.md).

## 2. Vanjska logistička shema (`shipments`, `scans`, `claims`, `tariffs`)

Logistička shema koristi distribuirane tabele `shipments` i `scans` (kolocirane po `shipment_id`), prateću tabelu `claims` i referentnu tabelu `tariffs`.

- **Troregionalna prospektivna logistika (`L2`, regioni EU, US i APAC, upiti `LQ1` do `LQ6`):** DDL, generator i učitavanje, uključujući dopunske tabele za kontrolu nekolociranih spajanja (`otpreme_coloc`, `otpreme_prevoznik`) i neravnomjernosti (`posiljke_skew`, `posiljke_unif`), nalaze se u [`benchmarks/reprezentacije-v1/live/setup_and_pilot.py`](../benchmarks/reprezentacije-v1/live/setup_and_pilot.py).
- **Dvoregionalna kontrolna logistika (regioni EU i US, upiti `Q01` do `Q12`):** regionalni DDL u shemi `freight_v1` i priprema nalaze se u [`benchmarks/prenos-logistika-v1/regional.sql`](../benchmarks/prenos-logistika-v1/regional.sql) i [`benchmarks/prenos-logistika-v1/prepare.py`](../benchmarks/prenos-logistika-v1/prepare.py).

## 3. Standardno opterećenje `TPC-H` SF=1 (`Q1` do `Q22`)

Standardno analitičko opterećenje `TPC-H` obuhvata osam tabela (`region`, `nation`, `supplier`, `customer`, `part`, `partsupp`, `orders` i `lineitem`), pri čemu su parovi `orders` i `lineitem` te `part` i `partsupp` kolocirani po ključu raspodjele u svakom regionu. Definicija raspodjele, učitavanja i generisanja SQL upita za troregionalni klaster s bazama PostgreSQL, Citus i globalnim analitičkim čvorom nalazi se u [`benchmarks/tpch-prenos/README.md`](../benchmarks/tpch-prenos/README.md) i [`benchmarks/tpch-prenos/load.py`](../benchmarks/tpch-prenos/load.py).

## 4. Katalog SQL upita i kompaktni ulazi za offline provjeru

[Vodič za arhivu](../provenance/ARHIVA.md) pokazuje kako pronaći pojedinačna
izvršenja, uključujući ponavljanja za H1 i H2 te logistički panel za H3.

- Kompletna mapa upita po shemama, tabelama i poglavljima rada nalazi se u [katalogu SQL upita](../benchmarks/KATALOG-UPITA.md).
- Za offline ponovno izvođenje svih proračuna iz rada bez podizanja baze dovoljni su mali verzionisani CSV i JSON ulazi u [`evaluacija/podaci/`](../evaluacija/podaci/) (0,8 MB, svih 16 SHA-256 kontrolnih suma) i paketu [`dokazi/`](../dokazi/).
