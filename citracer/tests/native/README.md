# Regresijski testovi PostgreSQL ekstenzije

<a id="fdw-callback-registration"></a>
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
