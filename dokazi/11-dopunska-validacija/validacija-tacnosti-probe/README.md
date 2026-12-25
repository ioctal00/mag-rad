# Žive probe tačnosti Citracera (`L1`, `L2`, `L3`)

Ovaj direktorij sadrži zaključane tabele mjerenja sa živog desetočvornog klastera
(PostgreSQL 18.4, Citus 14.0.1, `citracer_pg` 0.10.0) za tri nezavisne provjere
tačnosti iz Odjeljka 6.3 i Tabele 6 magistarskog rada:

| Datoteka | Provjera (Odjeljak 6.3) | Sadržaj |
| --- | --- | --- |
| `l1-nodes.csv` | Lokalizacija *disk spill* blokova (`pg_stat_database` + `log_temp_files = 0`) | Očitanja po čvoru na svih deset servera klastera: kumulativni upisani blokovi korijena (`blocks`, `written_B`), PID-ovi upita, broj i veličina privremenih datoteka iz loga i `pg_stat_database` za izvještaj od 11 redova (polazna, preoblikovana i *pushdown* izvedba) te šest izolovanih operator-kontrola. |
| `l1-operators.csv` | Lokalizacija *disk spill* blokova po operatorima | Detaljni pregled čvorova plana, roditelja i `temp_blks_written` za sve `L1` probe (uključujući pojavu eksternog sortiranja `external merge` od 29,2 MB na radnim čvorovima nakon *pushdown* optimizacije). |
| `l2.csv` | Izolacija konkurentnih sesija s identičnim SQL tekstom | Praćena sesija na istom shardu (`eu-worker-2`) uz `K = 1, 3, 7` istovremenih nepraćenih sesija s identičnim SQL upitom: `1/1` uparenih zadataka, `0` tuđih planova (`rejected_foreign = 0`) i `0 B` odstupanja. |
| `l2-worker-times.csv` | Vremenska preklapanja konkurentnih sesija (`L2`) | Pojedinačni vremenski intervali izvršavanja praćenog i nepraćenih radnih procesa na istom radnom čvoru (preklapanje svih 8 procesa duže od 3 s pri `K = 7`). |
| `l3.csv` | Nepotpunost traga pri ograničenju broja događaja | Ciljano spuštanje ograničenja prozora snimanja (`max_events = 2, 31, 32, 16384`) na determinističkom upitu sa 32 događaja na čvoru `eu-worker-1`: već pri `31` naspram `32` događaja bilježi se `window_budget` gubitak (`1`), trag se označava nepotpunim (`complete = False`, `account = partial`) bez prekida SQL upita, a pri povratu na `32` i `16384` obračun ponovo postaje potpun (`32/32`). |
