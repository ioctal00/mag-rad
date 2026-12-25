# Trošak praćenja na FDW grani

## Rezultat

| Upit | Ne snima | Snima | Razlika medijana | Porast |
| --- | ---: | ---: | ---: | ---: |
| Manji FDW tok | 1,391 s | 1,944 s | 0,553 s | 39,78% |
| Veći FDW tok | 15,665 s | 21,622 s | 5,958 s | 38,03% |
| Manji tok uz više računanja | 17,031 s | 17,811 s | 0,780 s | 4,58% |

Svaki red koristi sedam mjerenih parova, bez zagrijavanja. Dva duža upita
imaju približno trajanje bez praćenja, ali znatno različit dodatak. Samo
produžavanje računanja izraza nad istim tokom nije izazvalo trošak poput
obrade većeg toka. To ne uspostavlja ni fiksan dodatak ni univerzalni procenat.

Uparene razlike potvrđuju i varijabilnost. Kod manjeg toka svih sedam je
pozitivno, od 0,161 do 0,968 s. Kod većeg toka pozitivno je šest od sedam,
uz raspon od -1,562 do 7,148 s. Kod računskog upita pozitivno je pet od
sedam, od -0,727 do 3,671 s. Negativna razlika nije izbačena niti proglašena
ubrzanjem zbog praćenja. Jedan sporiji OFF prolaz većeg toka ostaje u uzorku.
Sedam parova daje opis ove probe, ne usku populacijsku granicu troška.

Sve tri varijante u tragovima imaju tri GAC operatora i 32 worker plana.
Broj operatorskih stavki zato sam ne objašnjava razliku. Povećan tok mijenja
i broj obrađenih redova, fetch ciklusa i privremeni rad, pa ovo nije izolovano
mjerenje troška mreže ili jedne funkcije kolektora. Nema izmjene metoda H1–H4.

## Pitanje i postupak

Mali dodatni panel provjerava zavisi li trošak aktivnog Citracera samo od
trajanja upita. Porede se veći tok redova i duže računanje nad manjim tokom.
Ovo je opis odabranih slučajeva, ne benchmark svih upita niti optimizacija alata.

| Slučaj | Regionalni SQL | Šta se mijenja na GAC-u |
| --- | --- | --- |
| `fdw_small` | `SELECT tenant_id, user_id FROM public.events WHERE ((tenant_id <= 40))` | Brojanje i dva zbira nad 512.000 redova |
| `fdw_large` | Ista projekcija uz `tenant_id <= 500` | Brojanje i dva zbira nad 6.400.000 redova |
| `fdw_compute` | Identičan SQL kao `fdw_small` | Dodano računanje `md5(repeat(user_id::text, 4696))` |

GAC čita `fdw_eu.events` kroz materijalizovani CTE. Time regionalni rezultat
zaista stiže na GAC, umjesto da se cijela agregacija pošalje regionu. Provjerava
se i stvarni `Remote SQL` svakog traga, ne samo plan prije izvršenja. Svi
rezultati se pročitaju do kraja. Zadržavaju se potpis i veličina skalarnog
rezultata, ne njegovi redovi.

Za svaki slučaj predviđen je jedan par zagrijavanja i sedam mjerenih parova.
Redoslijed slučajeva i aktivnog/neaktivnog snimanja nasumičan je unutar bloka
sa sjemenom 7411. To je 42 mjerena izvršenja, šest zagrijavanja i 24 traga.
Za ovaj vremenski zadatak ponavljanja su potrebna, za razliku od jednokratnog
popisa fizičkih oblika.

CPU faktor izabran je isključivo OFF probama s ciljem 15–25 sekundi. Pokušaji
512, 2591 i 4696 ostaju u `calibration.json`. Konačni SQL i protokol povezani
su kontrolnim sumama u `locked-queries.json` prije mjerenih parova. Početni
`preflight.json` opisuje nekalibrisani predložak, ne konačnu CPU instancu.

## Šta znači trajanje

Oba uslova koriste učitanu istu ekstenziju. OFF ne aktivira snimanje ovog
upita. ON uključuje detaljno praćenje s vremenima operatora. Regionalni
`auto_explain` ostaje uključen u oba uslova. Zato rezultat opisuje dodatni
trošak Citracera u postojećoj dijagnostičkoj konfiguraciji, a ne poređenje
potpuno neinstrumentirane i instrumentirane baze.

Mjeri se životni vijek procesa `psql` s potpunim čitanjem rezultata. Priprema
kontrolera, preuzimanje tragova i offline rekonstrukcija nisu uključeni.
Sažetak prikazuje medijane oba uslova, njihovu razliku i procenat. Zasebno se
čuvaju sve razlike ON minus OFF unutar parova, MAD i raspon. Razlika medijana
nije nužno medijan razlika.

## SQL i konfiguracija

Prenosivi izlaz je
`master-regimes-infra/generated/final-evidence/collector-fdw-overhead-followup-v1/`.
Izvorni lokalni run je istoimeni direktorij pod `generated/runs/`.

| Putanja u paketu | Sadržaj |
| --- | --- |
| `measurement/queries/` | Konačni GAC SQL za sva tri slučaja |
| `measurement/fdw-sql/` | Regionalni SQL iz pripremnog FDW plana |
| `results/*-remote.sql` | Regionalni SQL potvrđen u izvršenim tragovima |
| `results/summary.json` | Statistika, fizičke provjere i efektivne postavke pripisanih naredbi |
| `measurement/configuration/servers-before.json` i `servers-after.json` | Verzije, hardver, vrijednosti i jedinice serverskih GUC postavki |
| `measurement/configuration/fdw-options.json` | Server i table FDW opcije |
| `measurement/configuration/datagen/` | Izvorni manifest učitavanja, YAML profil, parametri generatora, raspodjela shardova i provjera živih podataka |
| `measurement/captures/` | Sažeti izvorni collector bundleovi, bez SQL rezultata |
| `measurement/resources/` | Resursne provjere prije i poslije izvršenja |
| `manifest.json` i `SHA256SUMS` | Popis i kontrolne sume prenosivih datoteka |

EU dataset nije ponovo učitavan. Izvorni `citus-datagen` profil je
`domain-validation-xlarge-v1`, sjeme 104729, 500 tenanata i 32 sharda.
Manifest bilježi 6.400.000 događaja, 100.000 korisnika i 400.000 globalnih
korisnika. Svaki tenant ima 12.800 događaja. Zadržan je originalni commit
generatora `cacbfdd7f7ac3f38d8e4f1e4469accae24aa6f53`, kao i zaseban podatak o
trenutno instaliranom generatoru. Podudarnost brojeva redova i tenant
raspodjele nije tvrdnja o bajt-identičnosti cijele baze.

GAC, EU koordinator i dva EU workera imaju po jednu logičku CPU jedinicu i
približno 2 GiB nominalnog RAM-a. Stvarni `MemTotal` ostaje zapisan. GAC sesija
koristi `work_mem=64MB`, `jit=off`, bez paralelnih workera i `temp_file_limit=2GB`.
FDW ima `fetch_size=1000` i `async_capable=false`. EU koordinator i workeri
zadržavaju postojeći `work_mem=64kB`, uz `hash_mem_multiplier=2`.
Regionalne i worker postavke nisu mijenjane i njihove efektivne vrijednosti
čuvaju se zasebno. GAC postavke ne treba pripisivati udaljenim backendima.
Ovo nije preporuka tih malih memorijskih budžeta za produkciju.

Prije i poslije provjeravaju se svih deset čvorova, isti binarni build,
postavke, podaci, WAN pravila i odsustvo gubitka događaja. Nema novih trajnih
postavki, restarta ili izmjena kolektora. U prenosivom paketu vrijednosti
konekcijskih opcija su izostavljene, bez promjene SQL-a i statistike.

## Reprodukcija

Iz ovog direktorija:

```sh
python3 -m unittest discover -s . -p 'test_*.py'
python3 analyze.py ../../../master-regimes-infra/generated/runs/collector-fdw-overhead-followup-v1 --out results
```

Iz prenosivog paketa, bez pristupa serverima:

```sh
sha256sum -c SHA256SUMS
python3 reproduction/analyze.py measurement --out /tmp/fdw-overhead-replay
```

Ranija [lokalna proba oblika plana](../collector-long-query-shapes-v1/README.md)
odvaja dvije od devet operatorskih stavki pri sličnom trajanju. Ona nema FDW
prijenos i koristi SQL timer. Njene rezultate ne spajamo u isti uzorak s ovim
klijentskim mjerenjem. Broj operatora sam za sebe nije uzrok ili prediktor
troška, jer su važni i prolazi redova, izrazi i materijalizacija.
