# Prenos H1 i H2 na logističke upite

**Izvedena kampanja.** Završeno je 18 pilotskih i 36 glavnih snimanja na jednom obimu od 125.000 pošiljki. U nastavku je predstavljen izvorni, širi plan kampanje, dok su ostvareni obuhvat, odluke po putanji i greške modela dokumentovani u [rezultatima vanjske provjere](rezultati-r2/README.md).

**Pitanje eksperimenta.** Mogu li reference naučene na shemi događaja prepoznati mjesto agregacije na novoj shemi, te čuvaju li prethodno naučeni prototipovi osobine izvršavanja kada se promijene poslovno pitanje i oblik plana? Hipoteza H1 primarno se ocjenjuje na šest uparenih upita, dok se za H2 uključuje i šest upita s unutrašnjom agregacijom ili prozorskom funkcijom kako bi evaluacija obuhvatila i slučajeve u kojima model može pogriješiti zbog potpuno novog oblika plana. Riječ je o prospektivnom testu na jednoj dodatnoj sintetičkoj shemi.

## Katalog upita

Pregled svih ključnih SQL upita rada s inline SQL tekstom nalazi se u [glavnom katalogu SQL upita](../KATALOG-UPITA.md).

| SQL | Poslovno pitanje | Šta se mijenja u odnosu na jednostavan zbir |
| --- | --- | --- |
| [Q01](pitanja/q01.sql) | Kolika je otpremljena masa po danu? | Kontrolni puni sken jedne tabele. |
| [Q02](pitanja/q02.sql) | Koliki je tarifni obračun po zoni za pošiljke teže od 10 kg? | Selekcija prije spajanja s tarifnom dimenzijom. |
| [Q03](pitanja/q03.sql) | Koliko je skeniranja već probilo obećani rok, po prevozniku? | Spajanje pošiljke s više skeniranja i poređenje dvije kolone. |
| [Q04](pitanja/q04.sql) | Koliki je iznos reklamacija po sedmici otpreme? | Spajanje s rijetkim zapisima. Jedna pošiljka može imati dvije reklamacije. |
| [Q05](pitanja/q05.sql) | Kolika je masa pošiljki bez reklamacije po terminalu? | Anti-spajanje. |
| [Q06](pitanja/q06.sql) | Koliko pošiljki ima petu kontrolnu tačku, a nema reklamaciju prvog tipa, po zoni? | Istovremeni uslov prisustva i odsustva uz referentnu dimenziju. |
| [Q07](pitanja/q07.sql) | Koliki je zbir sati kašnjenja po prevozniku pri posljednjem skeniranju? | Prvo maksimum po pošiljci, zatim spajanje s obećanim rokom. |
| [Q08](pitanja/q08.sql) | Na kojim je stanicama razmak između uzastopnih skeniranja bio veći od osam sati i koliko puta? | Funkcija `LAG` po pošiljci. Prvo skeniranje nema prethodnika. |
| [Q09](pitanja/q09.sql) | Koliki je iznos reklamacija po terminalu za pošiljke s oba razloga reklamacije? | Klauzula `HAVING` bira pošiljke prije povezivanja s terminalom. |
| [Q10](pitanja/q10.sql) | Kolika je ukupna masa deset najtežih pošiljki svakog terminala iz svakog regiona? | Regionalni rang. Kod jednakih masa odlučuje ID pošiljke. |
| [Q11](pitanja/q11.sql) | Koliki je sedmični zbir regionalnih dnevnih maksimuma broja skeniranja na jednoj stanici? | Brojanje po stanici, maksimum po danu, zatim zbir. |
| [Q12](pitanja/q12.sql) | Kolika je masa po prevozniku za pošiljke teže od prosjeka njihovog regionalnog terminala? | Prozorski prosjek po terminalu, zatim filtriranje i grupisanje po drugom ključu. |

## Podaci i mjerenja

[Regionalni SQL](regional.sql) deterministički generiše pošiljke, skeniranja, reklamacije i tarife. Pošiljke, skeniranja i reklamacije kolocirani su po pošiljci na 16 shardova po regionu, dok su tarife referentna tabela. Parni ID ide u EU, a neparni u US. Obimi su 125.000 i 2.000.000 pošiljki ukupno, s ugniježđenim identitetima. Pošiljka ima od dva do pet skeniranja, a reklamacije nastaju prema djeljivosti identiteta sa 7 i 19. Nova shema generiše se SQL-om kako bi veze među tabelama i redoslijed skeniranja bili potpuno provjerljivi.

Za upite `Q01` do `Q06` pogled `detail` predaje parove (grupa, vrijednost), a `partial` zbraja iste vrijednosti po grupi prije FDW prenosa, dok GAC u oba slučaja izvršava isti završni zbir. Za `Q07` do `Q12` koristi se samo `detail` kako bi se zadržali unutrašnji operatori upita. Svaka kombinacija obima i memorijskog budžeta ima 18 SQL ulaza. Dva obima, dva budžeta i 18 ulaza daju **72 stanja, 72 zagrijavanja i 216 mjerenih izvršenja**. Redoslijed četiri bloka i redoslijed upita u svakom krugu imaju fiksiran `seed`. Tri ponavljanja služe za medijan i iz njih se ne procjenjuju repne latencije.

## Priprema i izvođenje

Iz korijena repozitorija pokreće se priprema plana:

```sh
python3 benchmarks/prenos-logistika-v1/prepare.py local/logistika-plan-v1
```

Plan se upisuje isključivo u novi direktorij i sadrži SQL za svako izvršenje, regionalne poglede, GAC FDW tabele, provjeru ekvivalencije, raspored i SHA-256 ulaza. Za svaku skalu koristi se zasebna prazna eksperimentalna baza u dva regionalna klastera i na GAC-u, uz dva postojeća `postgres_fdw` servera i odgovarajuća korisnička mapiranja u GAC bazi. Postavljaju se PostgreSQL 18 i Citus s po dva workera u regionu, uz isključen lokalni paralelizam za eksperimentalnu ulogu, te se evidentiraju verzije svih komponenti uključujući Citracer. Primjer učitavanja jednog bloka koristi `libpq` servise podešene za eksperimentalne baze odgovarajuće skale:

```sh
src=benchmarks/prenos-logistika-v1
plan=local/logistika-plan-v1
psql -X 'service=freight_eu' -v ON_ERROR_STOP=1 -v n=125000 -v region=0 -v citus=on -f "$src/regional.sql" -f "$plan/views.sql"
psql -X 'service=freight_us' -v ON_ERROR_STOP=1 -v n=125000 -v region=1 -v citus=on -f "$src/regional.sql" -f "$plan/views.sql"
psql -X 'service=freight_gac' -v ON_ERROR_STOP=1 -v server_eu=freight_eu_srv -v server_us=freight_us_srv -f "$plan/foreign.sql" -f "$plan/equivalence.sql"
```

Nakon učitavanja provjeravaju se 62.500 odnosno 1.000.000 pošiljki po regionu, paritet, 181 tarifa, stvarni brojevi skeniranja i reklamacija, kolokacija, raspored shardova i šest nula u izlazu `equivalence.sql`. Nezavisni [oracle.py](oracle.py) računa svaki poslovni odgovor direktno iz identiteta pošiljki, bez SQL-a. Za svaki obim pokreće se na primjer `python3 "$src/oracle.py" 125000 local/logistika-odgovori-125k`. Format izlaza jeste sortiran UTF-8 tekst `k|total` sa završnim novim redom po grupi i odgovara izlazu `psql -XAt`. Svaki rezultat poredi se po vrijednostima ili SHA-256 otiscima kanonskih redova izvedenih iz vraćenog rezultata, a provjera se izvodi izvan mjerenog intervala.

Datoteka [ocekivani-odgovori.csv](ocekivani-odgovori.csv) sadrži broj grupa i SHA-256 za sve 24 kombinacije upita i obima. Lokalna provjera nad 4.096 pošiljki izvršila je svih 18 ulaza na PostgreSQL-u s dva regionalna prostora imena, a svaki potpuni rezultat podudarao se s nezavisnim Python proračunom. Fizičke planske oznake potvrđuju se tek tokom distribuiranog pilota.

Memorijski blok označava efektivni `work_mem` na regionalnim koordinatorima **i workerima** za namjensku izvršnu ulogu, dok GAC ima stalan `work_mem=64MB`. Bilježe se `hash_mem_multiplier=2` i `fetch_size=1000`, bez dodatnog WAN kašnjenja i bez konkurentnih klijenata. Prije promjene bloka završavaju se prethodne sesije eksperimentalne uloge i provjeravaju efektivne postavke u novim sesijama na svim slojevima. Svaki blok ima vlastito polazno stanje i dnevnik. Prije prvog bloka čuvaju se aktivna topologija, mapiranje GAC cilja na bazu, verzije, postavke uloga i baza te `qdisc` pravila i filteri SQL i agentskih ruta. Nakon posljednjeg bloka ili prekida vraćaju se početne postavke te se nove sesije i mreža provjeravaju prema istom polaznom stanju.

Prvo se izvodi tehnički pilot na 4.096 pošiljki u odvojenoj bazi. Pilot provjerava Citus podršku, efektivni plan, semantiku i dostupnost dokaza za svaki oblik. Ako Citus odbije neki oblik, nepodržani upit evidentira se u obuhvatu. Promjena upita zahtijeva novu verziju protokola prije glavnog mjerenja, a visoki ili niski ishodi modela ne koriste se za izmjenu upita.

Za inicijalizaciju dnevnika iz glavnog `plan.json` izdvajaju se koraci odgovarajućeg bloka u izvornom redoslijedu i upisuje `baseline_sha256` iz izmjerenog `baseline.json`, uz čuvanje veze na `LOCK.json` i putanja zaključanih SQL ulaza.

Kontroleru se šalje sadržaj SQL datoteke iz koraka plana, uz potvrđen cilj i identitet bloka. Čuvaju se `run_id`, SQL otisak, rezultat, trag, plan svakog sloja i stanje pokrivenosti, dok se zagrijavanja vode zasebno. Za prekide se koriste jedan lock po topologiji, dnevnik namjere prije slanja i usklađivanje `run_id` prije ponavljanja, prema [protokolu serijskih kampanja](../README.md#protokol-serijskih-kampanja).

## Ocjenjivanje prije otvaranja rezultata

**H1.** Primarni test obuhvata upite `Q01` do `Q06` u bloku `64 MB` na oba obima, što daje najviše 48 regionalnih odluka iz 24 globalna stanja. U izvršenim planovima provjerava se gdje je obavljena agregacija po ciljnom ključu, a nesprovedena intervencija broji se zasebno jer sam naziv pogleda ne određuje stvarnu oznaku. Za bazne emisije skena workera (`W`), regionalni izlaz (`R`), njihov par, omjer redukcije podataka (`DRF`) i klijentsko trajanje poredi se udaljenost od dvije historijske klase. Računaju se medijani tri opažanja svake koordinate, uključujući medijan pojedinačnih omjera. Fiksirane reference koriste sva četiri stara upita na srednjem obimu. Jednake udaljenosti unutar tolerancije `1e-12` daju nerazriješen ishod, a trajanje je zajedničko za oba regiona. Prijavljuju se tačne, pogrešne, nerazriješene i nedostupne odluke po upitu, uz poređenja `DRF` s `W`, parom i trajanjem na istim odlukama. Blok `1 MB` služi kao dopunska provjera osjetljivosti.

**H2.** Obuhvata svih 12 upita, oba obima i oba memorijska budžeta. Ciljevi su četiri opažena mehanizma plana iz ranijeg rada: privremeni upis workera, regionalni privremeni upis operatora, spajanje na workerima i regionalna agregacija. Oznake se izvode iz operatora nezavisno od prognoze, uz strogo razlikovanje fizički potvrđene nule od odsutnog dokaza. Za svaki par stanja i regiona traže se tri jednoznačno uparene putanje i svi izvorni operandi za šest starih koordinata. Koriste se medijani istih šest koordinata iz `path-features-freeze-v2`, uključujući originalni nazivnik regionalnog privremenog upisa. Prijavljuju se pokrivenost iz planirane 144 putanje po stanju i regionu, razlozi izostanka, udio svake klase i istovremena pojava najmanje dva poznata pozitivna mehanizma. Za primarni makro-MSE koriste se potpune četiri oznake i zajednički skup svih modela, a posebno se prikazuje greška po pojedinom mehanizmu na svim poznatim oznakama. Srednja greška računa se prvo po putanjama jednog stanja, zatim po stanjima jednog upita pa ravnopravno po upitima, a istim redom poredi se MAE šest standardizovanih koordinata. Upiti `Q07` do `Q12` izdvajaju se kao provjera zahtjevnijih oblika. Za ocjenu prednosti izvještavaju se razlike punog FCM-a prema dominantnom FCM-u, K-meansu i polaznoj procjeni, po upitu i ukupno, uključujući promjene poretka između MSE i MAE. Ako jedna klasa izostane, navodi se obuhvat i izostavlja zaključak o razlikovanju te klase.

[Fiksirani parametri](frozen.json) sadrže H1 centre, H2 parametre standardizacije i centre, pravila rekonstrukcije iz dominantnih članova starog korpusa ponderisanih po stanju, polazne učestalosti i SHA-256 izvornih tabela. Skripta [freeze.py](freeze.py) ponavlja obračun iz stare arhive, dok [score.py](score.py) prima po jedan JSON red po stanju i regionu s poljem `id`, objektom `h1` (`W`, `R`, `DRF`, `duration_ms`) i objektom `h2` (šest ključeva redom iz `frozen.json`), te vraća odluke, prognoze mehanizama i MAE. Nedostupni ulazi ostaju `null` uz zabilježen razlog i izvorni trag, a srednja kvadratna greška ocjenjuje se spajanjem tih izlaza s planskim oznakama. Povezana dokumentacija polaznog skupa nalazi se u [izvornoj H2 evaluaciji](../../dokazi/04-h2-grupisanje/path-clustering-v2/README.md).

Komande za reprodukciju referenci i pojedinačne prognoze:

```sh
python3 "$src/freeze.py" "$CITRACER_ARCHIVE_ROOT/master-regimes-infra/generated/final-evidence" "$CAPTURES_JSONL" /tmp/freight-model.json
cmp "$src/frozen.json" /tmp/freight-model.json
python3 "$src/score.py" < state-path-medians.jsonl > predictions.jsonl
```
