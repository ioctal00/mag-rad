# Katalog snimljenih SQL izvršenja

Ovaj direktorij sadrži shemu i skripte ([`shema.sql`](shema.sql), [`kolekcije.json`](kolekcije.json), [`pripremi.py`](pripremi.py) i [`pregled.py`](pregled.py)) za indeksiranje i pretragu **4.208 izvršenja snimljenih do 4. decembra 2026.** po identitetu `run_id`. Katalog povezuje tekst SQL upita, eksperimentalno stanje, topologiju, izvršene operatore i raspoložive dokaze, pri čemu se arhivska kopija ili naknadna obnova istog izvršenja pridružuju njegovom osnovnom zapisu.

U [arhivi podataka](../../provenance/ARHIVA.md) direktorij
`00-dataset-i-katalog/katalog-izvrsenja/` sadrži izvorni SQLite katalog.
Za 2.849 od 4.208 zapisa datoteka s istom kontrolnom sumom nalazi se u
izdanju od 23. decembra. Ostali zapisi čuvaju podatke o ranijim ogledima.
Za novija mjerenja
koriste se [popis H1](../../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv),
[popis H3](../../evaluacija/h3-odgovori/tragovi.csv) i `07-nova-mjerenja/INDEKS.csv`.
Oznaka `H1-500` u katalogu odnosi se na raniju seriju. Mjerenja iz rada
nalaze se u `02-makro-profil-h1/kampanja-500/` i imaju zasebne oznake `run_id`.

### Pretraga raspakovane arhive

Za čitanje kataloga dovoljna je cjelina 00. Opcija `--izvezi-trag` traži
datoteku prema kontrolnoj sumi, pa se može koristiti i nakon promjene
rasporeda direktorija. Sljedeći primjer izvozi snimak iz cjeline 08.
Naredbe treba pokrenuti iz korijena repozitorija, uz vlastitu vrijednost `A`.

```sh
A=/putanja/do/arhive
python3 datasets/katalog-izvrsenja/pregled.py --arhiva "$A" --korpus main_corpus --limit 3
python3 datasets/katalog-izvrsenja/pregled.py --arhiva "$A" \
  --id 20260825T213141.122174Z--n3-row-sample-colocated-dataset-n3-large-apac-do \
  --izvezi-trag primjer.json
```

Za izvršenja koja imaju samo sirovi paket koristi se izvorni snimak.
Ako tražena verzija traga nedostaje, alat to prijavljuje.

## Organizacija kolekcija i polazne tačke

Osam kolekcija u datoteci [`kolekcije.json`](kolekcije.json) grupiše 58 izvornih oznaka korpusa, čuvajući unutar svake izvornu kampanju, eksperimentalni slučaj i dostupne oznake ponavljanja.

| Cilj pretrage | Kolekcija ili korpus | Dostupni prateći izvori u paketu |
| --- | --- | --- |
| Dva izvršenja iste SQL familije s različitim fizičkim planovima (uključujući `events`, `users`, `global_users` i pogled `mr_joined_events_repartition`) | `osnovni-korpus` | Korpus `main_corpus` obuhvata 1.000 snimaka iz 500 stanja. [Izvorni inventar s familijama, postavkama i ponavljanjima](../../dokazi/06-reprezentacije-v1/inventar/execution_inventory.csv) |
| Isti izvještaj pri promjeni FDW postavke, obima, memorije ili mreže | `sql-i-profili` | Ranija serija `H1-500` obuhvata 500 mjerenja, 11 zagrijavanja i 13 profila. Za seriju iz rada koristi se [zaseban popis izvršenja](../../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv). |
| Druga topologija ili isti upit pod drugom podjelom rada | `topologija-i-okruzenje` | `topology_scaling` sadrži postavke s tri ili četiri regiona i po dva ili šest workera, `h3_controlled` odvojeno mijenja obim, kašnjenje i regionalni udio, dok dvojezgrena ćelija ima vlastiti korpus `cell-2vcpu`. [Panel H3](../../dokazi/05-h3-ponavljanje/h3-controlled-panel-v2/README.md) i [Ćelija s 2 vCPU](../../dokazi/11-dopunska-validacija/cell-2vcpu-v1/README.md) |
| Druge kombinacije tabela, spajanja i fizičkih mehanizama | `novi-upiti-i-logistika` i `mehanizmi-i-prenos` | Prva kolekcija obuhvata nove SQL oblike nad shemom `events` i logističku shemu (`shipments`, `scans`, `claims`, `tariffs`). Druga okuplja razvojne i prenosne panele, uključujući mješovita izvršenja jednog regiona. [Plan serije L1 do L3](../../dokazi/06-reprezentacije-v1/rezultati_live/campaign_plan.json) |
| Isti mehanizam pri kontrolisanoj promjeni pristupa podacima | `kontrolisani-panel-po-uzoru-na-tpch` | Za svako stanje navedeni su SQL upit, strategija izvršavanja, obim i familija. [Plan stanja](../../dokazi/07-faza2-obuhvat/faza2_live/campaign_plan.json) |
| Standardni `TPC-H` upiti (`Q1` do `Q22`) i dodatne FDW probe | `tpch-i-fdw` | Za `TPC-H` SF=1 sačuvani su broj upita i ponavljanje, dok pojedinačne probe nose vlastitu oznaku. [TPC-H SF=1 i izvorni SQL](../../benchmarks/tpch-prenos/README.md) |
| Dijagnostički primjeri samog instrumenta | `tehnicke-i-dopunske-provjere` | Obuhvata kontrolu prikupljanja, rekonstrukcije, vremena i pojedinačne arhivske primjere čija se svrha provjerava u pripadajućoj kampanji. |

## Pregled u izvornom radnom okruženju

Kada je lokalni SQLite katalog izgrađen iz punih arhivskih ulaza, naredbe alata [`pregled.py`](pregled.py) iz korijena repozitorija izdvajaju mjerenja po profilu i ispisuju SQL, profil, konkretne FDW grane i putanje dokaza:

```sh
python3 datasets/katalog-izvrsenja/pregled.py --korpus H1-500 --profil fdw-kasnjenje --faza measured --limit 3
python3 datasets/katalog-izvrsenja/pregled.py --id 20261204T043935.699377Z--h1v3-fdw-07-prvi-uski-kasnjenje-r1-a1
```

Opcija `--izvezi-trag /putanja/do/novi-trag.json` uz `--id` raspakuje kanonski JSON iz arhive. Za pretragu plana mogu se zadati na primjer `--operator 'Hash Join'`, `--tabela lineitem` ili `--topologija 'apac=6,eu=6,us=6'`. Pretraga tabele prihvata dio naziva, pa `lineitem` pronalazi i lokalne shardove kao što je `lineitem_114115`. Putanje u lokalnom katalogu su relativne prema korijenu radnog okruženja, a zapis `arhiva!član` označava pojedinačnu datoteku unutar arhive.

## Struktura podataka u katalogu

Definicija tabela i pogleda nalazi se u [`shema.sql`](shema.sql):

- **Identitet, upit i postavke.** Pogled `selection` sadrži jedan red po izvršenju. Kolona `inventory_phase` čuva oznaku iz inventara, a `phase` uključuje fazu iz pripadajućeg rasporeda kada je poznata. Vrijednosti poput `indexed` i `archived` označavaju porijeklo i same ne određuju eksperimentalnu ulogu mjerenja. Izvorni SQL ili tekst potvrđen normalizovanim otiskom dostupan je za 4.184 izvršenja. U 63 takva slučaja kolona `sql_source` završava s `#normalized_sql_hash` i vodi do SQL datoteke ili retka u izvornoj skripti, dok je za preostala 24 tekst prazan. U tabeli `runs` polje `sql_sha256` čuva otisak tačno onog teksta koji katalog prikazuje.
- **Eksperimentalni uslovi.** Tabela `planned_conditions` sadrži identificirano stanje, ponavljanje i planirane postavke iz četiri starija rasporeda. Za decembarskih 500 mjerenja tabela `campaign_design` daje izvornu grupu poređenja, upit i putanju SQL-a, a `profiles` vodi do profila i njegovih zasebnih očitanja. Tabela `session_settings` čuva postavke iz zahtjeva za konkretno izvršenje. Mrežni, hardverski (RAM i disk) te infrastrukturni profili glavnog klastera čuvaju se uz lokalnu izgradnju kataloga, a njihova primjenjivost na drugi datum ili drugu ćeliju provjerava se iz konteksta traga.
- **Mjesto mjerenja.** Tabela `topology` daje broj konfigurisanih workera po regionu iz snimljene topologije, dok `observed_regions` navodi regione prisutne u dostupnim planovima. Tabela `fdw_branches` zadržava zaseban red za svaku granu, pa EU može imati više redova za isti upit. Tabela `plan_roots` sadrži identitete raspoloživih planova, izvršenja i kursora s oznakama opsega `G` za GAC, `C` za regionalni plan, `W` za worker, `Ct` za koordinatorski zadatak, `Ci` za internu fazu Citusa i `Craw` za regionalni plan iz sirovog snimka. Tabela `operators` omogućava pretragu izvršenih operatora i relacija u tom opsegu, dok za same brojače, petlje i veze između događaja izvor ostaje trag iz polja `evidence_path`.
- **Potpunost.** Katalog obuhvata 4.087 potpunih tragova, 99 djelimičnih i 22 izvršenja sa sirovim zapisima. Za 511 izvršenja postoji novija provjera iz arhive, uključujući svih 11 zagrijavanja te serije, dok preostalih 3.697 nosi raniju ocjenu. Kolone `historical_quality` i `quality_source` čuvaju tu razliku. Kod 48 djelimičnih mjerenja te serije može se otvoriti rad po fazi preraspodjele, dok veza do pojedinačnog Citus zadatka nije potvrđena. Prazna vrijednost označava nedostajući podatak.
- **Kopije i isključenja.** Tabela `assets` povezuje original, alternativne arhivske kopije i sačuvane obnovljene dokumente. Tabela `excluded_files` zadržava putanju i razlog za 70 izvornih datoteka iz kojih prethodni inventar nije mogao izdvojiti upotrebljiv plan. Broj ovih datoteka nije broj dodatnih izvršenja, a ponovljeni pokušaji, zagrijavanja i više snimanja istog stanja mogu se razdvojiti pri izboru podataka za određenu analizu.

## Ponovna izgradnja kataloga

U punom radnom okruženju koje sadrži lokalne inventare i evidenciju obnove katalog se gradi offline iz korijena repozitorija naredbom:

```sh
python3 datasets/katalog-izvrsenja/pripremi.py --verify-files
```

Skripta [`pripremi.py`](pripremi.py) čita početni lokalni inventar, sačuvane projekcije planova i evidenciju obnove te zapisuje CSV tabele, SQLite bazu i manifest izgradnje u lokalni radni direktorij izvan javnog paketa.
