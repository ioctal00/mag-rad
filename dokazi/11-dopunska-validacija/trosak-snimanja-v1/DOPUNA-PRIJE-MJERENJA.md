# Dopuna protokola, zapisana prije prvog mjerenja

Pitanje, upiti, broj krugova, uslovi i obračun ostaju kao u `PROTOKOL.md`. SQL nije mijenjan. Ovdje su samo praktične pojedinosti.

1. **Pogled za upit 4.** Regionalni pogled `mr_joined_events_repartition` nije postojao na EU koordinatoru (uklonjen je pri obnovi podataka 7. 12.). Vraćen je iz `benchmarks/baseline/sql/created-view.sql` i uklanja se na kraju. Podaci nisu mijenjani.
2. **Bez snimanja.** Na GAC-u se poziva ista instalirana funkcija kontrolera koja izvršava i snimljeni upit: isti `psql`, isti sat, isti način primanja odgovora. Sesija samo nema oznaku za snimanje. Proba je potvrdila da tada nijedan čvor ne bilježi događaje.
3. **Postavke.** Sve ostaje na zatečenim vrijednostima klastera (GAC `work_mem` 4 MB, regionalni čvorovi 64 kB). Zahtjev ne mijenja nijednu postavku osim roka.
4. **Rok** je 300 s za svako izvršenje. Proba upita 4 trajala je oko 70 s.
5. **Pauza** od 2 s stoji prije svakog izvršenja. Sljedeće izvršenje počinje tek kada je trag prethodnog završen. Trag se preuzima i provjerava poslije cijelog para.
6. **Pozadinsko opterećenje u uslovu C** je ono iz ranijeg panela `benchmarks/rezijski-trosak-upareni`: `pgbench` sa četiri klijenta na GAC-u, koji bez pauze šalju `SELECT count(*) FROM pg_catalog.pg_class`. Pokreće se jednom, prije zagrijavanja, i radi neprekidno do kraja uslova. Direktno opterećuje GAC, a ne regione.
7. **Ispravan trag**: završen zahtjev, trag označen kao ispravan i potpun, sedam čvorova s dijagnostikom, bez gubitka i bez odbačenih događaja.
8. **Uslov B** koristi iste podatke (provjera brojem redova i otiskom sadržaja), istu biblioteku ekstenzije i isti kod kontrolera i agenata kao osnovni klaster.
9. **Pravilo za zaključak**: „sporije" samo ako je snimljeno izvršenje bilo sporije u svih osam parova. Svaki miješan predznak znači „razlika nije jasna".
10. Probna izvršenja su u `proba/` i ne ulaze u rezultat.
