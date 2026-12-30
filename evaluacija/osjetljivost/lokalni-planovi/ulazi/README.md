# Ulazi za ponovno mjerenje

Isti upit može dati isti odgovor, a da pri tome sortira drugi broj redova
ili upiše drugu količinu privremenih blokova. Za svaku se izvedbu zato
čuvaju SQL, postavke, profil podataka i otisak odgovora. Par za poređenje
upisa čine dva obračuna **istog novog traga**.

## Topologija i postavke

Deset instanci PostgreSQL-a 18.4 radilo je na jednom računaru. GAC je
preko `postgres_fdw` pristupao trima regionalnim koordinatorima. Svaki
regionalni klaster imao je dva radna čvora, Citus 14.0.1 i vlastitu bazu.
Veze su bile lokalne, bez dodatnog kašnjenja, kao što ni u odabranim
izvornim stanjima nije bilo dodatog WAN kašnjenja. Ova postavka služi
provjeri obuhvata planova. Vremena s nje ne ulaze u ocjene.

- Baze su koristile UTF-8, lokalitet `C`, vremensku zonu UTC, blok od
  8.192 B, `shared_buffers = 128MB`, `hash_mem_multiplier = 2` i
  `max_parallel_workers_per_gather = 2` prije primjene postavki upita.
  Citus je imao uključene `enable_repartition_joins` i `explain_all_tasks`.
- Na GAC-u su strani serveri `eu_citus`, `us_citus` i `apac_citus`.
  Dohvat je sinhron s najviše 1.000 redova po seriji. Za postavljanje servera
  i korisničkih veza služi konfiguracija vlastitog ispitnog klastera.
  Podaci za pristup nisu dio ovog skupa.
- Citracer bilježi stvarne planove, bafer, ugniježđena izvršenja i vremenske
  segmente. Uključeni su `capture_nested`, `capture_buffers`,
  `capture_executor_segments`, `capture_timing`, `verbose` i `propagate_trace_id`.
  `capture_citus_internal` i `capture_citus_control` su isključeni.
  `max_plan_bytes` iznosi 16.777.216. Red za predaju ima 64 mjesta
  od po 1 MiB. Granica čekanja na mjestu predaje je 5 s.
- [Tekstovi upita](../upiti.json) grupisani su prema SHA-256 otisku
  izvornog teksta. Za svaki upit primjenjuju se navedene postavke
  na GAC-u i pravilo poređenja rezultata. [Popis izvršenja](../izvrsenja.csv)
  povezuje upit s profilom, izvornim tragom i novim snimkom. Oznaka
  snimka je identifikator, a redoslijed mjerenja opisan je ispod.
  Upiti su pokretani jedan po jedan.

## Regionalno sabiranje

U praznim ispitnim bazama EU i US rješenje koristi
[regionalnu shemu](agregacija-region.sql) sa 16 shardova i
[strane tabele na GAC-u](agregacija-gac.sql). Mjernoj ulozi treba
omogućiti pristup shemi i čitanje tabela. Svaki region imao je
`work_mem = 64kB`. Na GAC-u su upiti zadali 64 MiB i isključili
paralelne radne procese za vlastiti plan.

Za svaki obim [punjenje tabele događaja](dogadjaji.sql) počinje s
praznom tabelom `events` u ispitnoj shemi. Parametar `obim` daje
broj događaja u oba regiona zajedno. Svaki drugi niz od 1.000
događaja pripada istom regionu. Za EU se u `psql` koristi
`-v paritet=0`, za US `-v paritet=1`. Npr. za prvi obim u EU
koriste se `-v obim=4000000 -v paritet=0 -f dogadjaji.sql`.
Između obima zadržavaju se shema i raspored shardova.

Prvo je ispitano 4.000.000 događaja, zatim 250.000 i 1.000.000.
Nakon punjenja provjereni su broj redova, jedinstvenost identifikatora
i vrijednosti svakog retka u odnosu na izraz iz generatora. Dva upita po
obimu imaju po tri ponavljanja. APAC ne učestvuje u tim upitima.

## Nekolocirano spajanje

[Profili](profili.csv) sadrže po jedan red za svaki region i skup.
Kolone `DATAGEN_*` su ulazi za [generator](../../../../datasets/citus-datagen/).
Datoteka `.yml` u [katalogu profila](../../../../datasets/profiles/corpus/)
nosi naziv profila bez završnog `-v1`. Sačuvani su otisci tih datoteka,
početne vrijednosti generatora, rasponi zakupaca i regionalni
`work_mem` u KiB. Odabir se zasniva na zapisima o stvarno učitanim
podacima. Ime šablona upita može upućivati na drugi profil.

| Redoslijed | Broj događaja u EU, US i APAC | Shardovi po tabeli | Izvršenja |
| --- | --- | ---: | ---: |
| Srednji, ravnomjeran | 200.000, 200.000, 200.000 | 32 | 34 |
| Srednji, veći udio APAC | 100.000, 100.000, 400.000 | 32 | 8 |
| Veliki, ravnomjeran | 1.000.000, 1.000.000, 1.000.000 | 64 | 34 |
| Veliki, veći udio APAC | 500.000, 500.000, 2.000.000 | 64 | 8 |

Generator u postupku `reset-and-load` zamjenjuje postojeće podatke pa
se koristi samo na namjenskim ispitnim bazama. Za svaku se bazu zadaju
regionalni parametri iz odgovarajućeg reda, veza na bazu i lokalna putanja
do generatora za `copy_pipe`. Poslije učitavanja kreira se
[regionalni pogled](spajanje-region.sql). Prije narednog punjenja iz ispitne
baze uklanja se taj pogled koji zavisi od tabela prethodnog skupa.
[Veze prema pogledima](spajanje-gac.sql) na GAC-u kreiraju se jednom.

U prva tri profila iz tabele koordinatori i radni čvorovi
koriste 64 KiB po operaciji. U posljednjem profilu EU ima 1 MiB,
a US i APAC po 4 MiB. GAC ima 4 MiB. U svakom skupu provjeren
je broj događaja po zakupcu, zbir vrijednosti, prvi i posljednji
datum događaja te raspored shardova u odnosu na sačuvane podatke
izvorne kampanje. Svako stanje ima dva ponavljanja.

## Ponovna provjera

U svakom bloku pokreću se pripadajući upiti po rastućoj oznaci
izvršenja. Novi čvorovi, procesi i planovi mogu dobiti druge
identifikatore. Za provjeru odgovora koriste se broj redova i
`rezultat_sha256`. Otisak komprimirane datoteke `novi_gz_sha256`
odnosi se samo na sačuvani snimak. Pri novom mjerenju očekuje se drugi
otisak datoteke čak i kad je odgovor jednak. Za provjeru iz sačuvanih
brojača dovoljne su [tabele iz dodatka](../README.md).
