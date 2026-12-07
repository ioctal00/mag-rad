# Reprezentativni SQL upiti iz glavnog teksta rada

Ovaj direktorij izdvaja pune SQL oblike četiri reprezentativna primjera iz magistarskog rada kako bi bili odmah dostupni bez pretrage čitavog korpusa. Za potpuni pregled svih ključnih SQL upita po poglavljima i shemama pogledati [glavni katalog SQL upita](../KATALOG-UPITA.md).

| Ključ upita | Datoteka | Mjesto u radu | Opis |
| --- | --- | --- | --- |
| `sql:izvjestaj-11-polazni` | [`01-izvjestaj-11-redova-polazni.sql`](01-izvjestaj-11-redova-polazni.sql) | Poglavlje 5 (Odjeljak 5.1, Ispis 1) | Polazni globalni izvještaj od 11 redova s `WITH ... AS MATERIALIZED` barijerama koje zadržavaju spajanje i agregaciju na GAC-u. |
| `sql:izvjestaj-11-spusteni` | [`02-izvjestaj-11-redova-spusteni.sql`](02-izvjestaj-11-redova-spusteni.sql) | Poglavlje 5 (Odjeljak 5.1 i 5.3), Prilog B (Ispis 2) | Ekvivalentno preoblikovanje sa spuštanjem spajanja i parcijalne agregacije u regione EU i US. Vraća isti rezultat od 11 redova, a za dvodecimalne vrijednosti polja `value` regionalno i završno zaokruživanje funkcijom `round` daju identičan ishod, dok se u opštem slučaju zaokruživanje primjenjuje tek na završnom GAC koraku. |
| `sql:h4-par1-nekolocirano` | [`03-skriveni-rad-par1-nekolocirano.sql`](03-skriveni-rad-par1-nekolocirano.sql) | Poglavlje 7 (Odjeljak 7.3, Par 1), Prilog B (Ispis 3) | Nekolocirana realizacija spajanja s najmanjim FDW prometom (`13,1 kB` na GAC-u iza `31,5 MB` regionalne preraspodjele). Kolocirana varijanta razlikuje se samo zamjenom pogleda u klauzuli `FROM` (tabela `users` umjesto pogleda `mr_joined_events_repartition` nad tabelom `global_users`). |
| `sql:h1-raspored-worker-1` | [`04-h1-raspored-worker-1.sql`](04-h1-raspored-worker-1.sql) | Poglavlje 7, Prilog B (Ispis 4) | Selektivni filter po ključu raspodjele `tenant_id` i uskom opsegu `user_id` koji spušta obradu do pojedinačnih shardova i koncentriše većinu lokalnog rada na jedan fizički worker. |
