# Prospektivna provjera prenosa na TPC-H SF=1

Na 16 provjerljivih SQL pitanja balansiranje razvojnog uzorka **povećalo je srednju kvadratnu grešku (MSE)** mekog K-means modela sa **0,02012 na 0,02667**. Uparena razlika iznosi **+0,00655** uz 95% bootstrap interval **[+0,00180, +0,01117]**. Prirodni uzorak dao je manju grešku na 12 pitanja, a balansirani na četiri (Q8, Q10, Q18 i Q19). Na logističkoj shemi ranija je analiza istih modela dala smjer suprotan ovom nalazu, sa 0,21117 na 0,14280. Preporuka za poglavlje 11 je navesti oba rezultata. Korist od balansiranja po regionalnom privremenom upisu zavisila je od ciljnog opterećenja. [Upareni rezultati](effects.csv) · [Rezultati po pitanju i sjemenu](mse.csv) · [Raniji nalaz na logistici](../08-revizija/rezultati/h3-balansiranje.csv)

## Šta je mjereno

Dana 29. novembra 2026. korištena je jedna DBGEN populacija od **8.661.245 redova** u osam tabela, uključujući 6.001.215 redova u `lineitem`. Svaka tabela podijeljena je po rasponima ključa između tri logička regiona. Svaki regionalni Citus imao je dva workera i 16 shardova po tabeli. Globalni koordinator (GAC) pristupao je preko ukupno 24 FDW particije. Ista populacija na jednoj PostgreSQL instanci dala je referentne rezultate za sve upite. Brojevi redova, granice ključeva i zbirovi hash vrijednosti tipiziranih redova povezuju regionalne dijelove s referentnim tabelama. Poslije mjerenja sve te vrijednosti ponovo su očitane. Eksperiment koristi upite izvedene iz TPC-H za provjeru prenosa. Iz ovog mjerenja ne izvodi se službeni TPC-H pokazatelj performansi. [Podaci](population.json) · [Raspored shardova](placements.json) · [Porijeklo generatora i prilagodbe SQL-a](../../benchmarks/tpch-prenos/README.md)

Protokol, SQL, redoslijed, ulazi za obuku i deset modela zaključani su prije tehničkog pilota. Tri pilotska upita koristila su sjeme 1973. Svih 22 glavna predloška koristila su sjeme 271828 i po dva ponavljanja sa zasebno promiješanim redoslijedom. Q15 koristi CTE za pomoćni pogled. Za svako uspješno izvršenje provjereni su broj redova i hash multiskupa rezultata prema istom SQL pitanju na jednoj instanci. Ova provjera utvrđuje podudarnost odgovora dvaju načina izvršenja za zadane parametre. [Zaključani protokol](PROTOKOL.md) · [Zaključani ulazi](LOCK.json) · [Raspored](schedule.json) · [Referentni odgovori](oracle.json)

| Ishod | Tehnički pilot | Glavno mjerenje |
| --- | ---: | ---: |
| Planirano | 3 | 44 |
| Poslano kontroleru | 3 | 41 |
| Tačan rezultat i potpun trag | 2 | 32 |
| Istek roka od 120 s | 1 | 6 |
| Pad procesa baze tokom snimanja | 0 | 3 |
| Ponavljanje izostavljeno poslije pada | 0 | 3 |

U pilotu su uspjeli Q1 i Q9, a Q21 je dostigao rok. U glavnom mjerenju Q3, Q17 i Q21 dostigli su rok u oba ponavljanja. Kod Q2, Q16 i Q20 GAC je u prvom prolazu izgubio PostgreSQL klijentski proces. PostgreSQL je prijavio signal 11 i automatski oporavak, a zapis jezgre locira pad u učitanoj biblioteci `citracer_pg.so`. Nakon provjere dostupnosti i konfiguracije izostavljeno je drugo slanje svakog od ta tri pitanja. Konkretan programski uzrok i ponašanje istog distribuiranog plana bez snimanja ostaju otvoreni. U poglavlju 6 vrijedi navesti sva tri incidenta kao ograničenje ispitane verzije instrumenta. [Svaki planirani pokušaj](runs.csv) · [Obuhvat po pitanju](coverage.csv) · [Zapisi o incidentima](incidents.json)

## Kako su nastale ocjene

Glavna 32 potpuna traga sadrže **342 regionalne putanje**, odnosno 171 par između ponavljanja. Ključ uparivanja čine predložak, region, položaj FDW grane u globalnom planu i hash normalizovanog udaljenog SQL-a. Deset parova imalo je nulte bazne emisije, regionalni izlaz i broj posjećenih FDW redova (W = Rg = C = 0). Omjeri su za njih nedefinisani. Preostalih **161 par iz 16 pitanja** imao je dokazan identitet, povezane zadatke workera, potpun osmodimenzionalni profil i iste četiri ciljne oznake u oba prolaza. Za svaki takav par uzeta je medijana svakog omjera prije transformacije i standardizacije. [Izvorni brojači i statusi](paths.csv) · [Uparivanje i razlozi isključenja](pairs.csv)

Modeli imaju šest prototipova. U svakom od pet izvlačenja oba modela uče iz 434 razvojne putanje. Prirodni uzorak izvučen je bez uslovljavanja, a balansirani ima 217 putanja sa privremenim upisom regionalnog koordinatora i 217 bez njega. Za četiri binarne osobine računata je kvadratna greška mekog izlaza. Putanje su prvo sažete unutar pitanja, potom pet izvlačenja. Svako pitanje ima jednaku težinu u krajnjoj procjeni. Interval je dobijen s 2.000 uparenih uzorkovanja SQL pitanja sa vraćanjem i odnosi se na 16 obuhvaćenih pitanja. Šest pitanja bez prihvaćenog para ne ulazi u njega. [Zamrznuti skaleri, prototipovi i dekoderi](modeli.json) · [Obrada tragova](../../benchmarks/tpch-prenos/analyze.py)

| Ciljna osobina | Prirodni uzorak | Balansirani uzorak | Razlika MSE |
| --- | ---: | ---: | ---: |
| Regionalna agregacija | 0,02736 | 0,05882 | +0,03146 |
| Regionalna preraspodjela | 0,00067 | 0,00021 | −0,00045 |
| Privremeni upis workera | 0,00852 | 0,00556 | −0,00296 |
| Privremeni upis regionalnog koordinatora | 0,04393 | 0,04210 | −0,00183 |
| **Prosjek četiri osobine** | **0,02012** | **0,02667** | **+0,00655** |

Najveća promjena greške odnosi se na regionalnu agregaciju, opaženu samo na tri putanje Q18. Za privremeni upis regionalnog koordinatora interval razlike obuhvata nulu [−0,02399, +0,01897]. U unaprijed određenom presjeku sa ranije korištenim motivima prošlo je šest od sedam pitanja, uz razliku +0,00791 [ +0,00329, +0,01326 ]. Za deset ostalih provjerljivih pitanja razlika je +0,00574 [−0,00098, +0,01241]. [Procjene i intervali za svih pet mjera](effects.csv)

## Šta je TPC-H dodao korpusu

U 129 od 161 para zabilježen je samo privremeni upis regionalnog koordinatora. U 29 parova sve četiri oznake bile su nula, a u tri je zabilježena samo regionalna agregacija. Sva tri potpisa već postoje u razvojnom skupu i logistici. U prihvaćenim parovima nema pozitivnog primjera regionalne preraspodjele ni privremenog upisa workera, pa njihove male greške ovdje opisuju predikcije pri odsustvu tih pojava. Udio putanja s upisom koordinatora iznosi **80,1%** na TPC-H (129/161), **81,6%** na razvoju (963/1.180) i **12,5%** na logistici (18/144). To pomaže pri tumačenju razlike između panela. Zaseban doprinos raspodjele potpisa, izbora SQL-a, memorije i fizičkog rasporeda ostaje nepoznat. [Potpisi i pitanja u sva tri skupa](physical-coverage.csv)

Raznovrsnost globalnog SQL-a ipak se vidi u planovima. Primjerice, glavni Q9 u oba izvršenja ima 18 regionalnih grana. Naknadni procijenjeni plan GAC-a za isto pitanje sadrži 18 FDW čitanja, sedam hash spajanja i dva merge spajanja. Njegovih 18 uparenih putanja ipak daje samo dva četverobitna potpisa. Zaključak za poglavlja 11 i 12 može se ograničiti na prenos zamrznutog dekodera i obuhvat opaženih mehanizama. Hipoteze o stabilnosti kroz skalu i WAN zahtijevaju mjerenja s promjenom tih uslova. [Izmjerene putanje](pairs.csv) · [Naknadni procijenjeni planovi](plan-shapes.json)

Mjerenje je provedeno u jednom podatkovnom centru u Amsterdamu, na jednoj skali, jednoj parametrizaciji glavnog panela i bez dodatnog mrežnog kašnjenja. GAC je tražio 64 MB `work_mem` po operaciji i `fetch_size` od 10.000 redova. Svježe prijave preko tri FDW veze i sa tri Citus koordinatora na svih šest workera pokazale su zatečenih **64 kB**. Svih 34 prihvaćena traga, uključujući pilot, u sažetku ciljnih backenda prikazuju `work_mem = 0`. Regionalni budžet naveden je prema neposrednom očitanju pri novim prijavama, a vrijednost GAC-a prema zahtjevima i ponovljenoj sesijskoj provjeri. Za pretvaranje privremenih blokova u bajtove svih 342 putanje koristile su veličinu bloka iz snimke čvora. [Provjere memorije](work-mem-probes.json) · [Veza arhive, zahtjeva i dijagnostike](archive-audit.csv)

## Reprodukcija i stanje servera

Samostalna skripta iz osnovnih brojača ponovo računa omjere, meke pripadnosti, 160 ocjena po pitanju, uzorku i sjemenu te intervale razlika. Potrebni su Python 3.11 ili noviji i NumPy. Druga komanda dodatno provjerava lokalne sirove arhive i kanonske tragove. Obje se pokreću iz korijena repozitorija. [Nezavisni obračun](provjeri.py) · [Kontrolne sume](SHA256SUMS)

```sh
python3 dokazi/09-tpch-prenos/provjeri.py
python3 dokazi/09-tpch-prenos/provjeri.py --archives local/tpch-sf1-prenos/runs
```

Završna provjera zatekla je početne sheme, postavke, ekstenzije i mrežne rute na svih deset čvorova. Uklonjeno je pet privremenih shema i radni fajlovi kampanje na serverima. Sva četiri cilja kontrolera prijavila su spremnost, a njegov dnevnik potvrđuje 44 jedinstvena poslana zahtjeva s pilotom. Dodatna privatna kopija 60 konfiguracijskih fajlova, uzeta tokom prvog glavnog prolaza prije prvog pada, ima iste SHA-256 sume kao završna kopija. Početna snimka aktivnih postavki i shema prethodi učitavanju podataka. Sirove arhive i operativni checkpoint ostaju lokalno za ponovno čitanje. [Zapis obnove](postflight.json) · [Porijeklo obračuna](provenance.json)
