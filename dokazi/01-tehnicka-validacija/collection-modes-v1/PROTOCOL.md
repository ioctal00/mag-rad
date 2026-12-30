# Dva pristupa prikupljanju Citracer traga

Datum definisanja: 2026-10-17. Ovo nije novi H1–H4 eksperiment.
Rukopis se u ovom koraku ne mijenja.

## Predmet

Poredimo dva implementacijska pristupa istom cilju, ne gotov standardni
profiler s Citracerom. `logs` je eksperimentalni rekonstruktor nad
standardnim PostgreSQL/Citus izvorima. `extension` je postojeći Citracer
pipeline s ekstenzijom, agentima i rekonstrukcijom. Prvi još nije
produkciono podržan alternativni backend cijelog TIR-a.

Oba koriste postojeće planove i auto_explain. Ekstenzija ne zamjenjuje
sve te izvore. Dodaje eksplicitne identitete i vlastita opažanja.

## Fiksirani uslovi

- Postojeći podaci, WAN, shardovi i deployment ostaju isti.
- Tri SQL oblika su više jednakih FDW grana kroz EU/US, veći FDW tok i
  repartition JOIN. SQL je isti u oba pristupa i rezultat se potpuno čita.
- Četiri restartna bloka, redoslijed `logs/extension`, `extension/logs`,
  `extension/logs`, `logs/extension`. Redoslijed upita je deterministički
  izmiješan. Svaka faza ima jedno zagrijavanje i dva mjerenja po upitu.
  Ukupno 48 mjerenih i 24 zagrijavajuća izvršenja. Tehnička proba je zasebna.
- `logs` učitava auto_explain, ali ne citracer_pg ni pg_stat_statements.
  Citracer servisi su zaustavljeni. Koristi detaljne planove, sve taskove,
  log_statement, citus.log_remote_commands, application_name i javne
  metapodatke FDW konekcija prikupljene u istoj sesiji.
- `extension` učitava citracer_pg i auto_explain, ne pg_stat_statements.
  Servisi rade i snimanje je potpuno. Dodatni log_statement i
  citus.log_remote_commands su isključeni, jer nisu potrebni tom pipelineu.
- Oba pristupa imaju auto_explain analyze, buffers, verbose, nested i
  timing uključene. GAC auto_explain je zajednička kontrola za provjeru
  planova i vremena. To je kontrolisana konfiguracija, ne tvrdnja da je
  svaki postojeći produkcijski profil identičan ovoj postavci.
- Isti PsqlQueryExecutor i njegova granica trajanja psql procesa koriste
  se u oba pristupa. U logovskom pristupu Python klijentski dio Citracera
  služi samo izvršavanju SQL-a i provjeri rezultata, bez DB ekstenzije,
  agenata ili njihovih privatnih događaja. To se ne predstavlja kao
  odsustvo dodatnog softvera. Oba koriste stream provjeru, bez čuvanja redova.
- Mali PL/pgSQL metapodatkovni dodatak je isti u oba SQL-a. Nema C testnog
  observera iz ranije funkcionalne kampanje. Ne ulazi u logovski matcher
  nijedan Citracerov dodatni identitet.

## Mjerenja

Primarno je trajanje izvršavanja i potpunog čitanja SQL rezultata, u ms.
Priprema, restart, prenos logova, preuzimanje traga i rekonstrukcija nisu
dio te granice. Vrijeme API zahtjeva nije direktno uporedivo sa SQL vremenom.
Bilježe se pojedinačne vrijednosti, medijani, rasponi i upareni odnosi
unutar bloka. Osam mjerenja po obliku/pristupu pripada samo četiri
restartna bloka. Ne procjenjujemo p95/p99 ili produkcijski throughput.

Odvojeno se čuva veličina cijelog logovskog prozora na čvorovima i broj
bajtova Citracerovog paketa. To nisu identični formati ni jednako filtrirani
skupovi. Ne računamo iz toga univerzalnu stopu kompresije.
Offline obrada se mjeri zasebno na sačuvanim dokazima i samo za imenovani
posao. Vrijeme jednostavnog parsiranja nije vrijeme izrade punog TIR-a.

## Prihvatanje i završetak

Isti hash i broj rezultatskih redova, potpuni logovski prozori bez rotacije,
potpuni Citracer tragovi bez gubitka, isti dataset i kod prije/poslije.
Provjeravaju se stvarno učitane biblioteke i efektivne postavke.
Nema selektivnog ponavljanja sporih opažanja. Neuspjeh ostaje evidentiran.
Timeout je 120 s po SQL-u, rok kampanje 90 minuta. Aktivni tuđi upiti,
OOM ili nedovoljno memorije/diska prekidaju postupak.
Sve role postavke, konfiguracije i servisi vraćaju se kroz finally blok.

Brzina nije unaprijed razlog izbora ekstenzije. Ako mjerenje ne pokaže
prednost, odluka se obrazlaže dokazanim mjernim mogućnostima i načinom
identifikacije. Ne dokazuje se da je ekstenzija jedini mogući način.
