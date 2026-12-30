# Regresijski testovi PostgreSQL ekstenzije

## Privremeni blokovi koordinatora

[Integracijski test](../test_coordinator_spill_native.py) pravi privremenu
instancu s jednim Citus čvorom i dva sharda. Komunikacija ide samo preko
privatnog Unix socketa. Potrebni su `initdb`, `pg_ctl` i `psql` na putanji,
uz instalirane ekstenzije `pg_stat_statements`, `citus` i `citracer_pg`.
Iz direktorija `citracer/` pod običnim korisničkim nalogom pokreće se

```sh
PYTHONPATH=src:. CITRACER_NATIVE_TEMP_ROOTS=1 python3 -m pytest -qs tests/test_coordinator_spill_native.py
```

Koordinator izvršava naredbe `DECLARE`, `FETCH` i `CLOSE` kakve šalje
`postgres_fdw`. Samo je opis poziva na GAC-u testni ulaz. Planovi i brojači
koordinatora i zadataka dolaze iz ekstenzije. Test u sesiji kursora provjerava
postavku `pg_stat_statements.track = top`. Za svaki upit izdvaja očitanje
jednog vršnog poziva `FETCH` i poredi ga sa zbirom vanjskog plana i pripreme.
Za zbir cijelog koordinatora dodaje još samo vršne naredbe zadataka u
drugim procesima na istom serveru.

U probnom pokretanju na PostgreSQL-u 18.4 i Citusu 14.0.1 pri veličini bloka
od 8 KiB dobijeni su sljedeći upisi.

| Upit | Vanjski korijen | Priprema | Drugi procesi | Citracer | pg_stat_statements |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sortiranje u zadacima | 0 | 0 | 658 | 658 | 658 |
| Priprema međurezultata | 0 | 831 | 0 | 831 | 831 |
| Funkcija unutar agregata | 308 | 0 | 0 | 308 | 308 |
| Priprema i funkcija u istom upitu | 308 | 832 | 0 | 1.140 | 1.140 |

U trećem i četvrtom upitu korijen SQL naredbe unutar funkcije također
prikazuje 308 blokova. Ti su upisi već u vanjskom korijenu. Količina
upisa pri sortiranju može se razlikovati između pokretanja, pa test
upoređuje očitanja iz istog izvršenja. Oba izvora koriste PostgreSQL-ove
brojače. Time se provjerava koji korijeni ulaze u zbir.

Test zatim ponavlja obračun istih snimaka bez zasebnih planova zadataka.
U vanjskom planu i dalje se vidi da je koordinator primio redove od svakog
zadatka. U prvom upitu bez planova zadataka iz zbira izostaje svih 658
blokova, pa je donja granica nula. Kod poziva funkcije u agregatu
ostaje svih 308. U oba slučaja Citracer označava zbir kao djelimičan.
Isti postupak nad [razvojnom arhivom](../../../evaluacija/osjetljivost/README.md)
objašnjava kako su tretirane putanje bez zasebnog plana zadatka.

<a id="fdw-callback-registration"></a>
## Pun bafer i ugniježđeni dohvat na istoj vezi

[Proba bafera i FDW veze](../test_transport_native.py) koristi privremenu
instancu PostgreSQL-a 18 s ekstenzijama `citracer_pg` i `postgres_fdw`.
Izvršava se na Linuxu kao običan korisnik s dostupnim `initdb`, `pg_ctl`
i `psql`. Instanca prima veze samo na lokalnoj adresi i privatnom Unix
socketu. Proba privremeno zaustavlja vlastiti pozadinski proces za upis
zapisa. Za to su potrebni `pidfd_open` i `pidfd_send_signal`.

Iz direktorija `citracer/` pokrenuti

```sh
PYTHONPATH=src:. CITRACER_NATIVE_TRANSPORT=1 python3 -m pytest -qs tests/test_transport_native.py
```

Šest naredbi vraća po jedan red i šalje ukupno 12 događaja. U bafer
stane osam. Uz rok od nula milisekundi četiri gubitka ulaze u
`dropped_full`, a uz 15 ms u `target_enqueue_timeouts`. U oba slučaja
`queue_drops` iznosi četiri. U zasebnom upitu dva kursora dijele vezu.
Iz njihovih prirasta mora se dobiti tačan prijem na vezi.

### Postavke sesije i paralelni sken

Ista komanda pokreće i dvije provjere korištene prije
[ponovnog mjerenja regionalnih putanja](../../../evaluacija/osjetljivost/lokalni-planovi/README.md).
U istoj sesiji `work_mem` se mijenja sa 64 KiB na 4 MiB pa vraća na
64 KiB. Svaka snimljena naredba mora zadržati vlastitu postavku, veličinu
bloka i postavke paralelnog rada.

U drugoj provjeri samo pomoćni procesi skeniraju 120.000 redova.
Filter propušta svaki treći red. Brojač skena mora pokazati 40.000
propuštenih i 80.000 odbačenih redova, bez ponovnog dodavanja brojača
pojedinačnih procesa. Test traži barem jedan pokrenut pomoćni proces.

### Provjera na TPC-H SF1

[Q22 i Q17](../test_tpch_transport_native.py) koriste isti privremeni
server s tri FDW veze. Potrebni su Python 3.11+, prostor za privremenu
bazu u `/tmp` (preporučeno barem 6 GB) i ulazi iz [pripreme
TPC-H](../../../benchmarks/tpch-prenos/README.md). Varijabla
`CITRACER_TPCH_SF1_ROOT` pokazuje na direktorij koji sadrži
`sql/main/global/q17.sql`, `sql/main/global/q22.sql`,
`src/pg_tpch/TPC-H-V3.0.1/dbgen/dss.ddl` i četiri DBGEN datoteke
`tables/{customer,orders,part,lineitem}.tbl`. Provjeravaju se kontrolne
sume prije korištenja ulaza. U [raspakovanoj arhivi](../../../provenance/ARHIVA.md)
ovi su ulazi u cjelini 05. Iz direktorija `citracer/` pokrenuti

```sh
A=/putanja/do/arhive
PYTHONPATH=src:. CITRACER_NATIVE_TRANSPORT=1 CITRACER_TPCH_SF1_ROOT="$A/05-tpch-sf1/tpch-sf1-prenos" \
    python3 -m pytest -qs tests/test_tpch_transport_native.py
```

Test poredi rezultat svake naredbe s odgovorom iz cjelovitih tabela.
Na svakoj vezi provjerava zbir po granama i ispisuje prijem te tri
pripadajuća iznosa u bajtovima. [Sačuvana očitanja](../../../evaluacija/osjetljivost/fdw-lokalno.csv)
omogućavaju provjeru zbirova bez učitavanja baze.

## Registracija FDW povratnih poziva

Skripta [`fdw_branch_install.sql`](fdw_branch_install.sql) otvara dva obična udaljena kursora na istom serveru. Pripadajuća nativna proba [`fdw_branch_install.c`](fdw_branch_install.c) registruje prvo stanje izvršioca dvaput, a drugo različito stanje jednom. Provjerava identitete obje tabele povratnih poziva, numeraciju grana i ponovljenu registraciju na granici opažanja prije vraćanja kursora u početno stanje. Proba se povezuje sa istim PGXS objektnim datotekama kao i ekstenzija i učitava se samo u testnoj sesiji.

Iz direktorija `citracer/` sljedeće naredbe izvršavaju se pod korisnikom operativnog sistema koji posjeduje privatnu testnu instancu PostgreSQL 18 s modulom `postgres_fdw` i lokalnim pristupom putem soketa. Prije pokretanja potrebno je postaviti `PGHOST`, `PGPORT` i `PGDATABASE` za nepraćenu superkorisničku sesiju na toj instanci.

```sh
pg_config=/usr/lib/postgresql/18/bin/pg_config
src=extensions/citracer_pg
probe_dir=$(mktemp -d)
make -C "$src" PG_CONFIG="$pg_config" with_llvm=no
cc -fPIC -shared -I"$src/include" -I"$("$pg_config" --includedir-server)" \
   tests/native/fdw_branch_install.c "$src/src/fdw_network.o" \
   "$src/src/tcp_info.o" "$src/src/config.o" -lpq -o "$probe_dir/fdw_branch_install.so"
psql -X -v probe_lib="$probe_dir/fdw_branch_install.so" -f tests/native/fdw_branch_install.sql
```

## Serijalizacija plana s ponovnim ulaskom za Citus podplanove

Skripta [`citus_subplan_explain_reentrancy.sql`](citus_subplan_explain_reentrancy.sql) pokreće praćeni kursor u stilu `postgres_fdw` nad pogledom s dva Citus podplana (emitovani `MATERIALIZED` CTE i agregat koji se ponovo čita putem `read_intermediate_result`). Serijalizacija vršnog plana pri naredbi `CLOSE` pokreće ugniježđene Citus izvršioce koji ponovo serijalizuju plan. Skripta također provjerava da korisnički `EXPLAIN ANALYZE` u praćenoj sesiji ne sadrži Citracerova polja. Izdanja koja su zamjenjivala `explain_per_node_hook` pri svakoj serijalizaciji gube vezu na `CLOSE c1` usljed signala `SIGSEGV` izazvanog neograničenom rekurzijom kuke. Test se pokreće na testnom Citus 14 koordinatoru s prethodno učitanom ekstenzijom `citracer_pg` i najmanje jednim workerom, pri čemu kreira i briše shemu `citracer_reentrancy_test`:

```sh
CITRACER_CITUS_REGRESSION=1 PGHOST=... PGPORT=... PGDATABASE=... \
  python3 -m unittest tests.test_explain_hook_reentrancy -v
```

Bez varijable `CITRACER_CITUS_REGRESSION=1` izvršavaju se samo provjere izvornog koda iz datoteke [`tests/test_explain_hook_reentrancy.py`](../test_explain_hook_reentrancy.py): globalna kuka se dodjeljuje samo pri instalaciji i uklanjanju, a serijalizacija mijenja jedino aktivni `ExplainState`.

## Pozadinski pisač

Test [`tests/test_status_writer_memory.py`](../test_status_writer_memory.py) izdvaja stvarne funkcije iz datoteke [`extensions/citracer_pg/src/background_worker.c`](../../extensions/citracer_pg/src/background_worker.c), tako da ispitni okviri ne sadrže odvojenu ponovnu implementaciju ponašanja koje se testira.

- Datoteka [`status_writer_harness.c`](status_writer_harness.c) obezbjeđuje praćenje alokacija i kontrolisane ulazno-izlazne greške. Pokreće 100.000 upisa statusa na svakoj od osam putanja i provjerava da nijedan privremeni međuspremnik niti opisnik datoteke ne ostaje otvoren.
- Datoteka [`writer_reload_harness.c`](writer_reload_harness.c) obezbjeđuje determinističku petlju pisača. Povećava, a zatim smanjuje konfigurisano ograničenje događaja i provjerava kapacitet proslijeđen funkciji preuzimanja iz reda u odnosu na stvarnu alokaciju.

Iz direktorija `citracer/` test se pokreće naredbom `python3 -m unittest tests.test_status_writer_memory -v` uz dostupan C prevodilac. Ovi ispitni okviri provjeravaju životni vijek memorije i granice međuspremnika, ali ne zamjenjuju prevođenje ekstenzije uz PostgreSQL zaglavlja niti testiranje stvarnog ponašanja dijeljene memorije i procesa. Prateći živi dokazi potiču iz arhivirane probe `collector-memory-repair-v1`.

## Datoteke čitača Citus emitovanja

Test [`tests/test_citus_broadcast_read_native.py`](../test_citus_broadcast_read_native.py) prevodi neizmijenjenu datoteku [`extensions/citracer_pg/src/citus_fetch.c`](../../extensions/citracer_pg/src/citus_fetch.c) uz minimalne PostgreSQL zamjenske definicije i pokreće [`citus_broadcast_read_harness.c`](citus_broadcast_read_harness.c). Ispitni okvir kreira direktorij oblika `base/pgsql_job_cache/<user>_<initiator>_<transaction>/` po uzoru na Citus 14 i provjerava: tačne `stat()` veličine za pojedinačne pozive `read_intermediate_result('<id>', ...)`, isključenje oblika s nizom, uklanjanje duplikata, ograničenje od 64 rezultata, praznu vrijednost bajtova za nedostajuću datoteku, neraščlanjen identifikator ili nezabilježen poziv `assign_distributed_transaction_id(...)`, poništavanje stanja na kraju transakcije, neizmijenjenu putanju paketnog preuzimanja `fetch_intermediate_results` i ravnotežu memorijskih alokacija. Ovaj okvir ne zamjenjuje prevođenje uz zaglavlja PostgreSQL 18 niti izvršavanje na stvarnom Citus 14 klasteru.

Arhivirane cjelovite provjere u datoteci [`tests/test_broadcast.py`](../test_broadcast.py) pokreću se isključivo kada varijabla `CITRACER_BROADCAST_BUNDLE` pokazuje na paket kolektora koji sadrži podplan `Send to N nodes`.
