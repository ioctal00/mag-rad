# `citracer_pg`

Ekstenzija `citracer_pg` predstavlja PostgreSQL proširenje zasnovano na kukama izvršioca koje za izričito praćene SQL naredbe emituje strukturisane događaje plana izvršenja. To je preferirani izvor stvarnih operatorskih metrika, dok ograničeni distribuirani prozori prikupljanja i raščlanjivanje PostgreSQL zapisa ostaju rezervni mehanizmi kompatibilnosti.

Ekstenzija se učitava pri pokretanju PostgreSQL servera. Postavka `citracer.enabled` služi za spremnost na nivou instalacije, a ne kao prekidač po pojedinačnom upitu. Snimanje na globalnom analitičkom čvoru (GAC) koristi sesijski identifikator `citracer.trace_id`, dok `postgres_fdw` prenosi svoj fiksni marker do regionalnog koordinatora. Na Citus koordinatorima verzija 0.9 koristi javnu Citusovu propagaciju naredbe `SET LOCAL` kako bi isti marker kopirala u sesije zadataka prije slanja na radne čvorove. Zbog toga kuke na workerima odbacuju nepovezane naredbe prije serijalizacije plana i prijema u red. Rezervni događaji uhvaćeni samo putem prozora zadržavaju praznu vrijednost `trace_id` i nose pripadnost isključivo u polju `capture_window_id`, čime se sprječava da nepovezana naredba zabilježena u istom prozoru preuzme identitet praćene sesije. Stari statički prekidač za interne Citus sesije ne može se uključiti jer bi stvorio neograničen režim prikupljanja na nivou čitavog servera.

## Šta ekstenzija prikuplja

Ekstenzija nadovezuje kuke `ExecutorStart`, `ExecutorRun`, `ExecutorFinish` i `ExecutorEnd`. Za svaku odabranu završenu naredbu bilježi sljedeće podatke:

- identitet čvora, OID baze i korisnika, identifikator pozadinskog procesa, identitet upita, traga i globalnog Citus PID-a te SHA-256 otisak izvornog teksta upita.
- vrijeme početka, završetka i ukupno trajanje prema satu čvora.
- strukturu operatora iz PostgreSQL prikaza `EXPLAIN ANALYZE`.
- stvarne i procijenjene brojeve redova, broj ponavljanja petlji, brojače bafera, privremene blokove, parametre sortiranja i heširanja te podatke o paralelnim workerima kada ih PostgreSQL prijavi.
- ugniježđene planove workera koje koriste Citusovi omotači instrumentacije.
- tačne vrijednosti `rows_written` i identifikatore rezultata koje vraća uobičajeni omotač `worker_partition_query_result` u Citusu 14, sačuvane po odredišnoj particiji.
- tačnu vrijednost `bytes_written` isključivo kada uhvaćena izlazna torka proizvođača izlaže tu kolonu (uobičajeni omotač u Citusu 14 je izostavlja, pa Citracer bilježi dostupnost bajtova kao nedostajuću umjesto da drugu kolonu tumači kao bajtove).
- tačan broj bajtova paketa koji vraća `fetch_intermediate_results` (na putanji razmjene između workera u Citusu 14, gdje Citus namjerno odbacuje taj skalar putem `CreateTupleDestNone()`, ekstenzija umjesto toga sabira tačne veličine imenovanih lokalnih međudatoteka na ciljnom čvoru prije čišćenja transakcije).
- za naredbu koja čita Citusov podplan emitovan putem `read_intermediate_result('<id>', ...)`, tačnu veličinu svake zasebne lokalne datoteke `<id>.data` na ciljnom čvoru (opažanje `citus_broadcast_read`). Citus 14 upisuje tu datoteku naredbom koordinatora `COPY "<id>" FROM STDIN WITH (format result)` u istoj distribuiranoj transakciji (binarno zaglavlje, redovi i završni zapis), pa njena veličina predstavlja materijalizovanu kopiju emitovanog podplana koju je taj čvor primio. Ta mjera nije zaokružena vrijednost `Intermediate Data Size` iz koordinatorovog `EXPLAIN` ispisa, nije uokvirivanje TCP niti libpq protokola i nije paket preraspodjele preuzet funkcijom `fetch_intermediate_results`.

Tačni brojači po operatoru (`Citracer Exact Rows`, `Citracer Exact Loops` i tačni brojevi uklonjenih redova) dolaze iz kuke `explain_per_node_hook` instalirane jednom pri učitavanju biblioteke. Kuka dopunjava isključivo objekat `ExplainState` koji Citracer trenutno serijalizuje, tako da korisnički `EXPLAIN` ostaje nepromijenjen. Serijalizacija podržava ponovni ulazak: kada Citus ispisuje podplanove distribuiranog plana, pokreće ugniježđene izvršioce čiji `ExecutorEnd` ponovo vrši serijalizaciju, a takav ugniježđeni poziv mijenja samo aktivni `ExplainState`. Zamjena globalne kuke oko svake serijalizacije u ranijim verzijama prije ove izmjene mogla je dovesti do lančanog pozivanja kuke same sebe i pada pozadinskog procesa signalom `SIGSEGV` u `ExecutorEnd` za praćeni upit sa Citusovim podplanovima, na primjer pri naredbi `CLOSE` nad `postgres_fdw` kursorom. Izdanja s podrškom za ponovni ulazak prijavljuju `"reentrant_plan_serialization": true` u rezultatu funkcije `citracer_capture_capabilities()`.

Ekstenzija ne stvara zasebne datoteke događaja za paralelne radne procese unutar jednog PostgreSQL čvora. Roditeljski plan sa čvorom `Gather` ili `Gather Merge` i dalje prijavljuje `Workers Planned`, `Workers Launched` i detalje radnih procesa. PostgreSQL već sabira brojače tih procesa u [ExecParallelRetrieveInstrumentation](https://github.com/postgres/postgres/blob/REL_18_4/src/backend/executor/execParallel.c#L981-L1005). Kuka zato čita zbir iz `planstate->instrument` samo jednom, uključujući petlje i redove koje je filter odbacio.

Za svaku praćenu naredbu snimaju se važeće postavke sesije. Vrijednost koju vrati `GetConfigOption` odmah se poredi ili kopira jer sljedeći poziv može prepisati isti memorijski prostor. [Integracijski testovi](../../tests/test_transport_native.py) obuhvataju promjenu memorijskog budžeta u istoj sesiji i sken u kojem sve redove obrađuju pomoćni procesi.

## Granica prema Citusu

Trenutni ugovor ne zahtijeva nikakvu izmjenu izvornog koda Citusa.

- Događaj s Citus koordinatora daje `Custom Scan (Citus Adaptive)`, distribuirane poslove, broj zadataka, odredišta workera, bajtove vraćenih torki, broj zavisnih poslova mapiranja i spajanja, veličinu međurezultata i tekstualne udaljene planove.
- Događaji s workera daju stvarni PostgreSQL plan za svako zabilježeno izvršenje sharda, zadatka mapiranja, spajanja, međurezultata ili završnog zadatka.
- Mjerenja bajtova Citusovih međurezultata prikupljaju se isključivo iz imenovanih kolona rezultata funkcija s provjerenim tipom. Bajtovi proizvođača opisuju međudatoteke kada je izložena kolona `bytes_written`, dok bajtovi preuzimanja opisuju čitav paket kopiranja i materijalizacije i ne dijele se na pojedinačne identifikatore rezultata.
- Obračun datoteka pri preuzimanju na workeru ne vrši pretragu čitavog direktorija. Ekstenzija prati kontrolnu naredbu `assign_distributed_transaction_id(...)` Citusa 14 u istom pozadinskom procesu, validira svaki identifikator rezultata iz poziva preuzimanja i poziva `stat()` samo za odgovarajuće datoteke u imenskom prostoru `base/pgsql_job_cache` te transakcije. Događaj bilježi jesu li bajtovi dobijeni iz skalarnog izlaza funkcije ili iz veličine datoteka na odredištu. Ako identitet transakcije ili bilo koja datoteka nedostaje, ne emituje se djelimičan zbir nego se polje za bajtove ostavlja praznim.
- Obračun čitača emitovanih podplanova koristi isti transakcijski imenski prostor. Ekstenzija raščlanjuje samo doslovne identifikatore rezultata u pojedinačnim pozivima `read_intermediate_result(...)` (oblik s nizom koji koriste zadaci spajanja u preraspodjeli je isključen), provjerava ih prema abecedi ključeva rezultata u Citusu, uklanja duplikate unutar naredbe, zadržava najviše 64 identifikatora i poziva `stat()` za svaku datoteku u `ExecutorEnd`, prije nego što Citus obriše direktorij na kraju transakcije. Redovi se na ovoj putanji ne presreću. Nedostajuća datoteka, neraščlanjen identifikator ili pozadinski proces bez zabilježenog poziva `assign_distributed_transaction_id(...)` ostavljaju `file_bytes` praznim uz kod razloga. Posljednji slučaj je očekivan za lokalna čitanja na koordinatoru (`write locally`), budući da inicirajući pozadinski proces nikada ne prima tu kontrolnu naredbu.
- Polje `application_name = citus_internal gpid=<id>`, identitet čvora, PID pozadinskog procesa, identifikator upita, nazivi relacija i shardova, identifikatori međurezultata i vremenske oznake povezuju slojeve izvršenja.

U ispitanoj verziji Citusa polje `Remote Plan` emituje se kao tekst bez navodnika unutar izlaza nalik JSON-u. Ekstenzija čuva izvorni sadržaj kao znakovni niz, a modul `citracer.agent.citus_json` primjenjuje adapter dekodiranja za odgovarajuću verziju bez mijenjanja izvornog dokaza.

## Izgradnja i konfiguracija

```bash
make PG_CONFIG=/usr/lib/postgresql/18/bin/pg_config
sudo make install PG_CONFIG=/usr/lib/postgresql/18/bin/pg_config
```

Biblioteka `citus` mora biti učitana prije `citracer_pg`:

```conf
shared_preload_libraries = 'citus,citracer_pg,pg_stat_statements'
citracer.enabled = on
citracer.capture_citus_internal = off
citracer.capture_nested = on
citracer.include_query_text = off
citracer.propagate_trace_id = on
citracer.spool_directory = '/var/lib/postgresql/citracer-events'
citracer.max_window_events = 16384
citracer.max_window_bytes = '256MB'
citracer.spool_max_bytes = '512MB'
citracer.spool_max_files = 16384
citracer.spool_min_free_bytes = '256MB'
citracer.queue_slots = 64
citracer.queue_event_bytes = '1MB'
citracer.batch_events = 64
citracer.flush_coalesce = '5ms'
citracer.flush_interval = '100ms'
citracer.target_enqueue_timeout = '5s'
citracer.spool_fsync = on
```

Izričito praćenje koristi identifikator na nivou sesije:

```sql
SET citracer.trace_id = 'example-run';
SELECT ...;
```

Provjera podržanih mogućnosti dostupna je putem SQL funkcije:

```sql
SELECT citracer_capture_capabilities();
```

Ako svaki regionalni koordinator i svaki worker prijavljuju tačnu propagaciju kroz Citus, agenti na workerima koriste pasivni režim `propagated_trace` i zahtijevaju tačan token traga. U suprotnom prelaze na prozor kompatibilnosti kojim upravljaju tri SQL funkcije:

```sql
SELECT citracer_capture_window_start('example-run', 900, true, false);
SELECT citracer_capture_window_status();
SELECT citracer_capture_window_stop('example-run');
```

Logički parametri biraju nepraćene vanjske sesije i interne Citus sesije. Po jednoj PostgreSQL instanci može biti aktivan samo jedan prozor u dijeljenoj memoriji. Svaki prozor ima vremenski rok trajanja (TTL) i fiksne budžete za broj događaja i veličinu serijalizovanih bajtova, a kontrolne funkcije su opozvane od uloge `PUBLIC` i dodjeljuju se isključivo ulozi agenta na čvoru. Postavka `citracer.capture_citus_internal = on` se odbija jer prikupljanje internih Citus sesija uvijek mora biti ograničeno jednim prozorom.

Pripadnost prozoru određuje se jednom u `ExecutorStart` i čuva u memorijskom kontekstu upita do `ExecutorEnd`. Zatvaranje ili zamjena prozora zato ne može promijeniti oznaku naredbe koja se već izvršava. Čišćenje pri grešci u PostgreSQL-u uklanja nedovršeno stanje upita bez objavljivanja završenog događaja.

## Prenos događaja

### Trošak mjerenja vremena

Postavka `citracer.capture_timing` uključuje ili isključuje mjerenje vremena po operatoru. Podrazumijevana vrijednost u samoj ekstenziji je isključena, dok postavka infrastrukture rada zahtijeva njeno uključenje. Isključivanje ove opcije zadržava brojače redova i uključenih bafera, ali uklanja početno i ukupno vrijeme operatora. Pri tome ne isključuje zasebno konfigurisanu postavku `citracer.capture_executor_segments` niti ukupno trajanje naredbe. Druga instrumentacija može i dalje zatražiti mjerenje vremena po operatoru, pa dostupnost tih polja treba provjeravati u samom snimljenom planu, a ne zaključivati iz jedne postavke.

Segmenti izvršioca podrazumijevano su uključeni i bilježe se samo za odabrane praćene naredbe, bez otvaranja neograničenog globalnog snimanja. Izričito isključenje putem `SET LOCAL citracer.capture_executor_segments = off` ostaje podržano. Postavka infrastrukture rada također podrazumijevano uključuje `track_io_timing` na svakom baznom čvoru. To predstavlja trajnu politiku instrumentacije, uključujući udaljene sesije, uz vlastiti režijski trošak, i ne može naknadno nadoknaditi ranije nedostajuće ulazno-izlazne podatke niti ukloniti ograničenje broja segmenata.

Ograničena proba mjerenja vremena (`collector-hotpath-probe-v1`, arhivirana izvan ovog paketa) ispituje ovaj kompromis na instaliranoj biblioteci, dok distribuirana provjera (`collector-overhead-current-v1`) odvojeno mjeri puno prikupljanje na četiri potpuna SQL oblika uz peti oblik preraspodjele označen kao nepotpun. Ovu opciju ne treba tiho isključivati u postupcima kojima su potrebna vremena operatora, niti pretpostavljati da promjena postavke u GAC sesiji automatski mijenja postavke na regionalnim koordinatorima i workerima.

### Isporuka događaja

Proces koji izvršava upit priprema događaj i predaje ga kroz red u dijeljenoj memoriji. Pozadinski proces zapisuje događaje na disk. Ako u redu nema mjesta za cijeli događaj praćenog upita, postavka `citracer.target_enqueue_timeout` određuje koliko dugo proces upita može čekati na prostor. Podrazumijevani rok je 5 s, a dopušteni raspon 0–60.000 ms.

- Uz pozitivan rok proces obavještava pozadinski proces i čeka. Istek roka povećava `target_enqueue_timeouts`.
- Uz nulti rok odmah odustaje od predaje ako nema mjesta i povećava `dropped_full`. Oznaka praćene naredbe ostaje ista. Događaji iz šireg prozora snimanja uvijek se predaju bez čekanja na prostor.

Oba uzroka gubitka ulaze u `queue_drops`. Broj isteka već je uključen u zbir. Zasebno se iskazuju preveliki događaji i gubici pri pisanju. Nulti rok isključuje samo čekanje na prostor, a priprema i kopiranje događaja i dalje troše vrijeme.

Periodični pisač statusa oslobađa svoj `StringInfo` međuspremnik nakon svakog završenog pokušaja, uključujući ulazno-izlazne greške. To je nužno čak i kada nijedno snimanje nije aktivno jer pozadinski radni procesi u PostgreSQL-u nemaju automatsko čišćenje transakcijskog konteksta. Međuspremnik za ponovnu upotrebu događaja prati stvarnu alociranu veličinu i povećava se pri ponovnom učitavanju konfiguracije prije nego što se veći kapacitet proslijedi funkciji preuzimanja iz reda. Regresijski testovi nalaze se u [`tests/test_status_writer_memory.py`](../../tests/test_status_writer_memory.py) (uz arhiviranu probu `collector-memory-repair-v1`).

Nakon buđenja putem zasuna (latch), pisač čeka najviše `citracer.flush_coalesce` (podrazumijevano 5 ms) prije pražnjenja reda. Ovo kratko ograničeno kašnjenje spaja susjedne završetke u jedan trajan paket umjesto da svako pojedinačno buđenje izaziva zaseban `fsync`. Postavljanjem ove vrijednosti na nulu omogućava se trenutno pražnjenje. Pisač zatim zapisuje najviše `citracer.batch_events` JSON redova u privremenu datoteku, opciono poziva `fsync` i objavljuje završeni paket atomičnim preimenovanjem. Registracija pisača uklanja se pri izlasku PostgreSQL procesa, a provjera i broja procesa i PID-a sprječava slanje signala zastarjeloj registraciji nakon ponovnog pokretanja pisača.

```text
ExecutorEnd
    -> bounded shared-memory queue
    -> PostgreSQL background worker
    -> atomic JSONL batch
    -> node agent
```

Datoteka `citracer-status.json` izlaže trenutnu dubinu reda, vršnu popunjenost, brojače stavljanja u red, preuzimanja iz reda i zapisa na disk, broj čekanja, vrijeme čekanja i broj isteka roka za ciljne događaje, razloge odbacivanja kandidata, greške pri upisu i događaje izgubljene nakon preuzimanja iz reda. Agent na čvoru bilježi status prije i poslije svakog snimanja i prijavljuje razliku brojača zajedno s oznakom `loss_observed`.

Parametar `citracer.max_plan_bytes` određuje logičko ograničenje veličine događaja, dok `citracer.queue_event_bytes` određuje veličinu jednog fizičkog slota u dijeljenoj memoriji. Jedan logički događaj može zauzeti više slotova te se rezerviše, rekonstruiše i uklanja atomično. Vrijednost `citracer.max_plan_bytes` ne smije premašiti proizvod `citracer.queue_slots * citracer.queue_event_bytes`, a pokretanje servera odbija nevaljanu kombinaciju. Odbacivanje na granici logičkog ili ukupnog kapaciteta uvećava brojač `dropped_oversize`, tako da nedostajući veliki plan ne može biti prijavljen kao potpun snimak.

Odabrane naredbe emituju i mali događaj `postgres_executor_lifecycle` u fazi `ExecutorStart`. Uhvaćena greška izvršavanja ili otkazivanje upita emituje završni događaj `aborted` sa istim rednim brojem naredbe u pozadinskom procesu. Uspješno izvršavanje koristi završeni plan kao završni dokaz i ne udvostručuje ga drugim zapisom životnog ciklusa. Nagli pad pozadinskog procesa zato može ostaviti vidljiv zapis `started` bez završnog dokaza, što potrošači moraju označiti kao prekinuto, a ne završeno izvršenje.

Agent poredi brojače na početku i na kraju snimanja. Polje `queue_started_at_unix` označava kada je red napravljen. Ako se red promijeni, brojač se smanji ili podaci nedostaju, tačan broj gubitaka ostaje nepoznat i snimak je djelimičan. [Lokalna proba](../../tests/native/README.md) provjerava oba načina predaje.

Dokument statusa prati shemu [`schemas/postgres-plan-queue-status.schema.json`](../../schemas/postgres-plan-queue-status.schema.json), dok događaji plana prate shemu [`schemas/postgres-plan-event.schema.json`](../../schemas/postgres-plan-event.schema.json).

Agent na čvoru pri obradi ovih paketa dodaje poseban sažetak `event_classification` koji broji uočene, prihvaćene, tuđe i neispravne zapise. Ova lokalna klasifikacija na čvoru namjerno je odvojena od gubitaka u redu i od naknadne korelacije među čvorovima. Široki prozor na workeru može propustiti ispravan tuđi Citus događaj kao kandidata, a korelacija putem globalnog PID-a, krajnje tačke, linije pozadinskog procesa i teksta SQL zadatka može ga naknadno isključiti iz kanonskog ciljnog traga. Nijedan od tih putova isključenja ne predstavlja gubitak u prenosu.

Polje `plan_payload` čuva izvornu PostgreSQL listu formata `EXPLAIN FORMAT JSON`. Agent na čvoru nakon validacije raspakuje njen jedinstveni vršni plan. Citracer ne prepravlja vanjske JSON graničnike unutar pozadinskog procesa baze.

Prije svake objave pisač provjerava ukupan broj bajtova objavljenih i zastarjelih privremenih paketa, broj datoteka paketa i rezervu slobodnog prostora na datotečnom sistemu. Prelazak bilo kojeg praga aktivira zajedničku zaštitu prihvatnog direktorija, prazni red u memoriji, odbija nove događaje i označava aktivni široki prozor kao iscrpljen. Rad se nastavlja tek kada zauzeće padne ispod konfigurisanih ograničenja. Odbacivanja i prelazi zaštite izloženi su u `citracer-status.json`. Snimak koji aktivira zaštitu ne može biti označen kao potpun, dok već objavljeni dokazi ostaju dostupni.

Agent na čvoru ima jednog vlasnika snimanja po čvoru. Snimanja pokrenuta putem kontrolera uključuju opciju `consume`: nakon što se svi zapisi u novom objavljenom paketu uspješno raščlane, agent uklanja taj paket jer su prihvaćeni zapisi već kopirani u artefakt snimka, a tuđi zapisi izričito klasifikovani izvan opsega. Paket koji sadrži oštećene ili nepodržane zapise zadržava se radi pregleda. Direktni pozivaoci API-ja agenta mogu isključiti potrošnju kada namjerno žele zadržati izvorne datoteke. Ovim se sprječava gomilanje ispravnih mješovitih paketa tokom kampanje uz očuvanje sigurnog zaustavljanja za dokaze koje agent ne može protumačiti. Tvrda zaštita prihvatnog direktorija ostaje krajnja odbrana od popunjavanja diska, a ne zamjena za redovno čišćenje.

## Zaštita od zagađenja snimka

Operativne instalacije trebaju koristiti režime `session_trace` i `propagated_trace`. Regionalni `window_untraced` i radnički `window_citus` režimi mogu zabilježiti nepovezane sesije i ostaju rezervni mehanizmi kompatibilnosti. Kada je uključeno široko nepraćeno snimanje, agent primjenjuje zasebno, kraće ograničenje trajanja `max_broad_capture_seconds`.

Slojevi ograničavanja obuhvataju izričit identitet traga, jednog vlasnika i TTL po širokom prozoru, budžete broja događaja i bajtova po prozoru, ograničeni red u dijeljenoj memoriji, zaštitu prihvatnog direktorija po broju bajtova, broju datoteka i slobodnom prostoru, poseban budžet agenta na čvoru te brojače gubitaka koji sprječavaju da iscrpljen snimak bude označen kao potpun.

## Funkcionalna provjera ekstenzije

Na sistemu PostgreSQL 18.4 sa Citusom 14.0 isti upit snimljen istovremeno putem ove ekstenzije i putem modula `auto_explain` dao je istu strukturu od dva operatora, isti strukturni SHA-256 otisak i jednake direktno uporedive brojače. Tekst upita i proteklo vrijeme namjerno su izuzeti iz poređenja jednakosti.

Ograničeni nalet od 500 snimljenih naredbi dostigao je vršnu popunjenost reda od 8 od 64 slota. Svih 500 događaja je trajno zapisano, red se vratio na nulu, a svi brojači odbacivanja i grešaka pri upisu ostali su na nuli. Pet uzoraka od po 100 upita imalo je medijan vremena izvršavanja od 1,82 s s isključenim snimanjem i 1,72 s s uključenim snimanjem. Ta mala razlika tumači se kao šum ponavljanja, a ne kao ubrzanje. Provjera nije otkrila vidljivu regresiju pri ovom opterećenju, ali ne predstavlja univerzalnu gornju granicu režijskog troška.

Dodatna distribuirana proba uporedila je prvobitni pisač zasnovan samo na isteku roka sa završnim pisačem zasnovanim na zasunu i spajanju u prozoru od 5 ms, dok se isti ciljni upit izvršavao uz 0, 10 i 50 nepovezanih upita s GAC-a prema Citusu. Pri opterećenju od 10 konkurentnih upita broj odbacivanja zbog punog reda opao je sa 101 na 66, dok je obuhvat cilja ostao potpun na svih 128 izvršenja. Pri opterećenju od 50 konkurentnih upita red je ostao zasićen: broj odbacivanja promijenio se sa 758 na 963, dok se broj uparenih ciljnih izvršenja na workerima povećao sa 103 na 121 od ukupno 128. Broj dvosmislenih uparivanja cilja ostao je nula u svim uslovima. Ovi rezultati potiču iz pojedinačnih opterećenih snimanja, a ne iz kontrolisanog mjerenja propusnosti, budući da raspoređivanje i varijacija keša nisu bili izolovani i rezultat ne dokazuje monotono smanjenje odbacivanja. Provjera ipak potvrđuje brzo buđenje pisača, izričit obračun gubitaka i bolje očuvanje cilja u posmatranom zasićenom snimku. Fiksni kapacitet reda, serijalizacija plana i propusnost trajnog upisa ostaju tvrde granice.

Distribuirana Citus proba također je povezala sva 32 plana zadataka zabilježena na ispitnom workeru sa odgovarajućim podskupom od 64 regionalne SQL naredbe zadataka putem polja `source_text_sha256`. Tekst SQL naredbi na workeru nije sačuvan i nijedan nepovezani otisak zadatka nije prihvaćen.

Izvorni otisak namijenjen je tačnom spajanju po jednakosti. Budući da je deterministički, ne anonimizira predvidive SQL naredbe. Postavka `citracer.include_query_text=off` uklanja potpun tekst upita, ali detaljan plan i dalje može otkriti nazive relacija, predikate i doslovne vrijednosti. Arhive snimaka stoga zahtijevaju kontrolu pristupa u oba režima.
