# Živa validacija: trajna materijalizacija i četverorežimski režijski trošak

Mjerenja su provedena 1. 12. 2026. od 18:03 do 19:48 UTC na deset čvorova
(GAC `eu-analytics-1`, tri regionalna Citus koordinatora i šest radnih čvorova,
PostgreSQL 18.4, isti `citracer_pg.so` sa SHA-256 `3b51b87b…` na svim čvorovima).
Ovdje su tabele i SQL upiti za studiju materijalizacije iz Odjeljka 10.2
i ogled troška iz Odjeljka 6.2.2. Izvorni snimci dostupni su u
[zasebnoj arhivi](../../../provenance/ARHIVA.md).

## Početno stanje klastera

- SSH je radio na svih 10 čvorova. `postgresql` i `citracer-agent` bili su aktivni svuda, a `citracer-controller` na GAC-u. Kontroler nije imao aktivnih runova.
- `tc netem` je bio isključen na svim čvorovima. GAC `enp8s0` je imao `mq` s `fq` djecom.
- `shared_preload_libraries` je `citus,citracer_pg,pg_stat_statements` na regionalnim čvorovima i `citracer_pg,pg_stat_statements` na GAC-u.
- Na regionalnim čvorovima uloga `postgres` u bazi `app` ima `session_preload_libraries=auto_explain` (`log_analyze=on`, `log_timing=off`, `log_buffers=on`, `citus.explain_all_tasks=on`). FDW s GAC-a se spaja kao `postgres`, pa se taj regionalni `auto_explain` primjenjuje na svaku FDW i Citus sesiju.
- Početni snimak stanja zabilježen je u lokalnoj arhivi sesije (`k0-pocetno-stanje.json`).

## Eksperiment 1: materijalizovani pogledi, trošak osvježavanja i svježina

**Postupak.** Privremena shema `mv_case_study` na GAC-u sadržavala je `mv_q1_fanin` i `mv_q2_preagg`. Shema je uklonjena nakon mjerenja ([e1-materijalizacija/cleanup.json](e1-materijalizacija/cleanup.json)). Korišteni upiti su:

- **Q1 fan-in** ([sql/q1_fanin.sql](sql/q1_fanin.sql)): `events` iz tri regiona preko FDW-a, agregacija na GAC-u po regionu i satu. Daje 73 reda.
- **Q2 regionalna predagregacija** ([sql/q2_preagg.sql](sql/q2_preagg.sql)): `GROUP BY date_bin('1 day')` se potiskuje na Citus koordinatore. Daje 94 reda.

`REFRESH MATERIALIZED VIEW` se snima kroz Citracer preko privremenog cilja `gac_mv` (`read_only=false`). Cilj je dodat read-only bind-mountom kopije `controller.json` kroz systemd drop-in u `/run`. Izvorni fajl nije mijenjan, a nakon uklanjanja SHA-256 aktivne konfiguracije jednak je izvornom.

WAN profil od 60 ms primijenjen je kao `prio` + `netem delay 60ms` na izlazu GAC-a (`enp8s0`), samo za TCP :5432 prema trima koordinatorima. Agent (:8743) i kontroler (:8750) su ostali netretirani. Izmjereni TCP-connect RTT je 60,5–60,7 ms na :5432 i 0,26–0,34 ms na :8743. Nakon mjerenja qdisc je vraćen na `mq`/`fq`, identično početnom stanju.

Po stanju je urađeno jedno zagrijavanje i 5 mjerenih ponavljanja. Redoslijed krakova je rotiran po ponavljanju. Ukupno je bilo 72 Citracer runa, svi `complete`, s potpunim capture-om, 10 queue zapisa po runu i 0 gubitaka. Upit i čitanje MV daju **identičan SHA-256 rezultata** (Q1 `f2868267…`, 73 reda; Q2 `de53e137…`, 94 reda).

| Upit | WAN | Krak | Medijan [min–maks] ms | Do spremnog traga (medijan) | B (FDW TCP) | W (redovi workera) | T_w | T_c | T_GAC | D_rep |
|---|---|---|---|---|---|---|---|---|---|---|
| Q1 | 0 | direktno | 2.222,0 [2.191,8–2.263,7] | 4.086,8 | 12.410.907 B | 220.030 | 0 | 10.133.504 B | 4.956 B | 0 |
| Q1 | 0 | REFRESH | 2.123,6 [2.034,9–2.147,4] | 3.910,4 | 12.410.907 B | 220.030 | 0 | 10.133.504 B | 4.956 B | 0 |
| Q1 | 0 | čitanje MV | 50,7 [47,7–50,8] | 1.255,0 | 0 (nema FDW grane) | 0 | 0 | 0 | 0 | 0 |
| Q1 | 60 | direktno | 24.564,5 [24.461,9–24.687,2] | 26.476,1 | 12.410.907 B | 220.030 | 0 | 10.133.504 B | 4.956 B | 0 |
| Q1 | 60 | REFRESH | 24.606,3 [24.439,6–24.820,2] | 26.438,4 | 12.410.907 B | 220.030 | 0 | 10.133.504 B | 4.956 B | 0 |
| Q1 | 60 | čitanje MV | 51,9 [47,2–58,5] | 1.262,5 | 0 | 0 | 0 | 0 | 0 | 0 |
| Q2 | 0 | direktno | 7.204,5 [6.750,4–7.792,0] | 9.110,2 | 6.920 B | 6.800.000 | 605.986.816 B | 147.456 B | 0 | 0 |
| Q2 | 0 | REFRESH | 7.236,2 [7.045,0–7.489,8] | 9.199,7 | 6.920 B | 6.800.000 | 605.986.816 B | 147.456 B | 0 | 0 |
| Q2 | 0 | čitanje MV | 46,8 [45,9–57,1] | 1.251,7 | 0 | 0 | 0 | 0 | 0 | 0 |
| Q2 | 60 | direktno | 9.927,3 [9.180,3–10.247,7] | 12.046,4 | 6.920 B | 6.800.000 | 605.986.816 B | 147.456 B | 0 | 0 |
| Q2 | 60 | REFRESH | 9.925,5 [9.740,9–11.003,3] | 12.068,9 | 6.920 B | 6.800.000 | 605.986.816 B | 147.456 B | 0 | 0 |
| Q2 | 60 | čitanje MV | 52,4 [50,5–54,4] | 1.253,9 | 0 | 0 | 0 | 0 | 0 | 0 |

Svaki MV zauzima 24.576 B na GAC-u (`pg_total_relation_size`). Fizičke mjere bile su identične u svih 5 ponavljanja svakog stanja. Mjere su izvedene iz tragova postojećim ekstraktorom `benchmarks/reprezentacije-v1/inventar/build_inventory.py`. Tabele: [e1-materijalizacija/sazetak.csv](e1-materijalizacija/sazetak.csv) i [e1-materijalizacija/izvrsenja.csv](e1-materijalizacija/izvrsenja.csv).

**Nalaz.** Citracer pokazuje da je `REFRESH` fizički isto izvršenje kao direktni federirani upit. B, W, T_w, T_c, T_GAC i D_rep su jednaki do bajta, a trajanje je u granicama šuma (−4,4% do +0,4%). MV ne smanjuje cijenu jednog izračuna, nego je premješta s puta čitanja u ciklus osvježavanja. Čitanje traje 47–52 ms bez obzira na WAN. Q2 pri 60 ms: 9.927 ms prema 52 ms, uz 0 B FDW prometa, 0 regionalnih redova i bez 606 MB privremenog upisa na workerima.

**Tačka isplativosti** po ciklusu osvježavanja s N čitanja. MV je isplativ kada vrijedi R + N·r < N·d, odnosno N* = R / (d − r). Za FDW bajtove N* = B_R / B_d = 1,000 u sva četiri stanja ([e1-materijalizacija/isplativost.json](e1-materijalizacija/isplativost.json)).

| Upit | WAN | N* (vrijeme) | Ušteda po čitanju |
|---|---|---|---|
| Q1 | 0 | 0,978 | 2.171 ms, 12,41 MB FDW |
| Q1 | 60 | 1,004 | 24.513 ms, 12,41 MB FDW |
| Q2 | 0 | 1,011 | 7.158 ms, 6,8 M redova, 606 MB T_w |
| Q2 | 60 | 1,005 | 9.875 ms, 6,8 M redova, 606 MB T_w |

MV se dakle isplati od **drugog čitanja po ciklusu**. Ako je λ broj čitanja u sekundi, a Δ period osvježavanja, MV štedi kada vrijedi λ·Δ > ~1.

**Kompromis svježine.** Ova mjerenja daju trajanje R, a ostalo slijedi iz PostgreSQL semantike i nije posebno mjereno:

- Rezultat MV je star najviše Δ + R. R iznosi 2,1 s ili 24,6 s za Q1 (0 ili 60 ms) i 7,2 s ili 9,9 s za Q2.
- Obični `REFRESH` drži `ACCESS EXCLUSIVE` bravu tokom R, pa čitanja MV čekaju do R.
- `CONCURRENTLY` traži jedinstveni indeks i dodatni diff rad. Nije mjeren.

Ako SLA traži starost ispod S, mora vrijediti Δ ≤ S − R. Pri 60 ms WAN-u, za Q1 to znači S > 24,6 s. Za strožiji SLA ostaje direktni upit, uz punu cijenu po čitanju. Kašnjenje od 60 ms povećava R za Q1 11,6× (220 FDW fetch ciklusa po 1.000 redova), a za Q2 samo 1,37×.

## Eksperiment 2: režijski trošak prema vanila PG i `auto_explain`

**Režimi.** Svi su mjereni na istom klasteru, s 0 ms WAN-a, na upitima `fdw_flow` (`large-fdw-flow.sql`, `work_mem` 4 MB) i `gac_finalize` (`gac-heavy-finalization.sql`, 64 kB) iz `benchmarks/baseline/sql/queries/`. Hash rezultata svakog izvršenja provjeren je prema referentnom panelu (`d6762536…`, 3 reda; `8a4dd22e…`, 1 red).

1. **vanilla:** `citracer_pg` je uklonjen iz `shared_preload_libraries` na **svih 10 čvorova**. `citus` i `pg_stat_statements` su ostali. `citracer-agent` i `citracer-controller` su zaustavljeni. Odsustvo `citracer_pg.so` potvrđeno je u `/proc/self/maps` nove sesije na svakom čvoru.
2. **idle:** izvorna konfiguracija s učitanom ekstenzijom, aktivnim agentima i bez snimanja.
3. **auto_explain:** vanila konfiguracija plus sesijski `LOAD 'auto_explain'` na GAC-u (`log_min_duration=0`, `log_analyze`, `log_buffers`, `log_timing`, `log_format=json`). Svako izvršenje je zapisalo tačno 1 plan (medijan 9.878 B za fdw_flow i 11.347 B za gac_finalize) s 3 `Foreign Scan` čvora. U planu nema ničega s regionalnih koordinatora ni workera.
4. **full:** puno Citracer snimanje kroz kontroler. Svih 24 snimka su `complete`, s 10 queue zapisa i 0 izgubljenih ili odbačenih događaja. Mjereno je i SQL vrijeme i vrijeme do spremnog traga.

**Dizajn.** Šest faza V-L-V-L-V-L, gdje je V vanila konfiguracija, a L izvorna. Prije svake faze restartovan je cijeli klaster redoslijedom workeri → koordinatori → GAC. U svakoj fazi i po upitu: jedno zagrijavanje po kraku i 4 mjerenja po kraku u ABBA nizu. To daje **12 mjerenja po kraku i upitu**. Ukupno je bilo 120 SQL izvršenja, sva s ispravnim hashom.

Tokom cijelog eksperimenta regionalni `auto_explain` (`session_preload_libraries` uloge `postgres`) bio je isključen u **svim** krakovima, kako bi „vanila“ zaista bila bez dijagnostike. Vraćen je na kraju, s identičnim nizom `setconfig`.

Vremenska granica je životni vijek `psql` procesa. Direktni krakovi koriste isti CSV čitač i istu funkciju čekanja procesa (`wait_for_query_process`) kao kontroler.

| Upit | Krak | n | Medijan ms | IQR [Q1–Q3] | min–maks | Do spremnog traga |
|---|---|---|---|---|---|---|
| fdw_flow | vanilla | 12 | 1.554,4 | 168,3 [1.516,6–1.684,9] | 1.477,6–2.004,3 | n/p |
| fdw_flow | idle | 12 | 1.568,1 | 59,1 [1.527,9–1.587,0] | 1.461,4–1.721,7 | n/p |
| fdw_flow | auto_explain | 12 | 1.639,2 | 389,5 [1.542,6–1.932,1] | 1.466,8–2.688,8 | n/p |
| fdw_flow | full | 12 | 1.755,3 | 120,7 [1.712,2–1.832,9] | 1.621,2–1.877,1 | 3.481,1 (3.357–3.686) |
| gac_finalize | vanilla | 12 | 2.105,4 | 127,1 [2.042,3–2.169,4] | 1.974,8–2.446,1 | n/p |
| gac_finalize | idle | 12 | 2.077,8 | 108,0 [2.036,7–2.144,6] | 1.945,2–2.270,1 | n/p |
| gac_finalize | auto_explain | 12 | 2.096,9 | 136,3 [2.066,2–2.202,5] | 1.978,8–2.340,8 | n/p |
| gac_finalize | full | 12 | 2.336,4 | 184,4 [2.265,6–2.450,0] | 2.179,4–2.647,5 | 4.085,9 (3.859–4.307) |

Kontrasti su dati kao procenat i 95% bootstrap interval sa 10.000 uzoraka i sjemenom 20261201. „Upareno“ znači susjedni par istog upita unutar iste faze, bez restarta između njih.

| Kontrast | fdw_flow | gac_finalize |
|---|---|---|
| idle prema vanilla, pasivni trošak učitanih hookova (medijani) | **+0,88%** (+13,7 ms) [−9,8; +4,1] | **−1,31%** (−27,7 ms) [−5,0; +3,9] |
| auto_explain prema vanilla, upareno | +3,11% [−1,3; +10,3], 8/12 pozitivnih | −1,80% [−3,6; +4,6], 5/12 |
| full prema idle, upareno | **+12,17%** [+9,2; +15,7], 12/12 | **+11,58%** [+9,1; +17,5], 11/12 |
| full prema vanilla (medijani) | +12,93% (+200,9 ms) [+0,8; +19,3] | +10,97% (+231,0 ms) [+5,6; +17,5] |

**OLTP kontrola.** pgbench je radio sa 4 klijenta, 15 s, skriptom `SELECT count(*) FROM pg_class`, jednom po fazi, s 0 grešaka.

| Čvor | vanilla | idle |
|---|---|---|
| GAC | 10.466,9 TPS (0,382 ms) | 10.463,5 TPS (0,383 ms), −0,03% |
| eu-coord-1 | 601,0 TPS (6,71 ms) | 655,3 TPS (6,11 ms) |

Tabele: [e2-cetverorezimski-trosak/sazetak.json](e2-cetverorezimski-trosak/sazetak.json), [e2-cetverorezimski-trosak/izvrsenja.csv](e2-cetverorezimski-trosak/izvrsenja.csv) i [e2-cetverorezimski-trosak/pgbench.csv](e2-cetverorezimski-trosak/pgbench.csv).

**Nalaz.**

1. Za učitanu neaktivnu ekstenziju nije utvrđena pouzdana promjena trajanja. Oba intervala obuhvataju nulu, uz razlike medijana od +0,9% i −1,3%. Propusnost na GAC-u promijenila se za −0,03%.
2. GAC `auto_explain` s punim `ANALYZE`/`TIMING` košta malo (+3,1% i −1,8%, intervali sadrže 0). Ipak vidi samo GAC plan: tri `Foreign Scan` čvora bez ijednog regionalnog ili worker operatora.
3. Puno Citracer snimanje cijelog klastera dodaje **~12% SQL vremena** prema neaktivnoj ekstenziji (+190 do +260 ms), dosljedno u 23/24 para. Vrijeme do spremnog traga je 3,5 s za fdw_flow i 4,1 s za gac_finalize, oko 1,7–1,9 s iznad SQL vremena.

## Razlika prema uparenom panelu u `dokazi/08-revizija/`

U ovom ogledu snimanje je u odnosu na neaktivnu ekstenziju produžilo upite za oko 12%. U ranijem uparenom ogledu iz `dokazi/08-revizija` porast je iznosio 3,68% i 5,98%. Ogledi se razlikuju u dvije važne pojedinosti.

1. **Regionalni `auto_explain`.** U ogledu s četiri načina rada regionalno zapisivanje planova bilo je isključeno. U 39 snimaka ranijeg uparenog ogleda u direktoriju `01-validacija-i-trosak/upareni-online-panel/` u arhivi vidi se uključeno automatsko učitavanje modula na regionalnim čvorovima. Iz razlike između ogleda ne može se izdvojiti njegov trošak.
2. **Kvantizacija čekanja.** `benchmarks/rezijski-trosak-upareni/remote.py` mjeri direktni krak sa `subprocess.run(timeout=…)`, pri čemu petlja čekanja u koraku do 50 ms sistematski povećava direktno vrijeme za 0–50 ms (u prosjeku ~25 ms), dok kontrolerov krak to nema. Pokušaj sa starim čekanjem dao je +10,43% i +9,38% naspram +12,17% i +11,58% s tačnim čekanjem (razlika ~1,8–2,2 pp).

U tekstu Odjeljka 6.2.2 za ovaj se ogled navodi porast medijana prema bazi bez Citracera (`full vs vanilla`). To je 12,9% za `fdw_flow` i 11,0% za `gac_finalize`. [Tabela 5](../trosak-snimanja-v1/README.md) koristi druga mjerenja i osnovicu s učitanom ekstenzijom.

## Bilješke o operativnim pokušajima

- `e1/main-pokusaj1`: SSH timeout pri otvaranju tunela, prije ijednog mjerenja; `netem` nije bio primijenjen.
- `e2/main-pokusaj1`: `ALTER SYSTEM SET shared_preload_libraries = 'citus,pg_stat_statements'` upisao je jedan citirani element, pa je `apac-worker-1` bio nedostupan ~1,5 min; izvorni `postgresql.auto.conf` vraćen je na svih 10 čvorova uz potvrđen SHA-256 i ispravljenu sintaksu liste.
- `e2/main-pokusaj2`: provjera `pg_file_settings` odbila je postmaster parametar prije restarta; prekid bez promjene stanja.
- `e2/pokusaj3-kvantizovano`: potpun skup od 120 izvršenja sa starim načinom čekanja (potvrda efekta kvantizacije od ~2 pp).
- `e2/main`: konačni pokušaj čiji su kurirani rezultati sačuvani u `e2-cetverorezimski-trosak/`.

## Završno stanje klastera (verifikovano)

Završni postflight pregled svih 10 čvorova potvrdio je povratak na početno stanje:

- Identični `shared_preload_libraries`, `citracer.*`, `work_mem`, `jit`, SHA-256 `.so`, `pg_db_role_setting` (uključujući regionalni `auto_explain`), SHA-256 `postgresql.auto.conf`, `qdisc` (`mq`/`fq`), 0 `netem` pravila i 0 aktivnih klijenata.
- Kontroler nudi samo izvorne ciljeve `gac`, `apac`, `eu` i `us` (svi read-only); privremeni drop-in i `mv_case_study` uklonjeni su.
- Završni smoke snimak `fdw_flow` (`20261201T184830.026145Z--dop-postflight-smoke`) bio je `complete`, `valid`, 0 izgubljenih događaja, hash `d6762536…` (3 reda), B = 12.410.907 B i W = 220.030.

## Datoteke i provjera integriteta

Ovaj paket sadrži kurirane rezultate ([e1-materijalizacija/](e1-materijalizacija/), [e2-cetverorezimski-trosak/](e2-cetverorezimski-trosak/)) i SQL definicije ([sql/](sql/)). Za ponovno pokretanje mjerenja uživo na vlastitom PostgreSQL 18 / Citus 14 klasteru koriste se isti SQL upiti iz `sql/` i `benchmarks/baseline/sql/queries/` preko Citracer kontrolera.

Kontrolne sume nalaze se u [../SHA256SUMS](../SHA256SUMS):

```sh
(cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
```
