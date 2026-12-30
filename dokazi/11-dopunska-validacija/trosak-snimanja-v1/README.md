# Trošak snimanja (`trosak-snimanja-v1`)

Izvor za tabelu troška snimanja u Odjeljku 6.2.2. Izmjereno 15. 12. 2026.

Svaki od četiri upita izvršen je u osam parova, bez snimanja i sa snimanjem. Ekstenzija je učitana u oba slučaja, pa se mijenja samo snimanje. Isti ogled ponovljen je u tri uslova. Glavni ogled ima 192 mjerena izvršenja.

| Oznaka | Uslov |
| --- | --- |
| A | osnovni klaster bez regiona APAC (7 čvorova, 1 vCPU) |
| B | kontrolni klaster `eu-us-gac-2c` (7 čvorova, 2 vCPU) |
| C | osnovni klaster uz četiri `pgbench` klijenta koji opterećuju GAC |

Svih 216 izvršenja (192 mjerena i 24 zagrijavanja) uspjelo je iz prvog pokušaja. Odgovori su jednaki, a 108 tragova potpuno je i bez gubitaka.

## Dopunski parovi

Dva slučaja s miješanim predznakom izmjerena su istog dana s više parova, po planovima zapisanim prije mjerenja. Tabela u radu za njih koristi **sve** parove, glavne i dopunske.

| Slučaj | Glavni | Dopunski | Svi parovi, medijan razlike |
| --- | ---: | ---: | --- |
| Upit 3, uslov A | 8 | 20 | +0,26 s (3,2%), sporije u 20 od 28 |
| Upit 4, uslov B | 8 | 12 + 12 | +1,1 s (2,4%), sporije u 23 od 32 |

- Odluka o spajanju parova donesena je poslije mjerenja. Samo dopunski parovi daju +4,3% za upit 3 i +1,1% odnosno +3,5% za upit 4. Nije izdvojen najpovoljniji skup.
- [upit3-parovi](dopunski-parovi/upit3-parovi/PLAN.md): oba izvršenja para daleko od početka minute.
- [upit3-minuta](dopunski-parovi/upit3-minuta/PLAN.md): 40 izvršenja bez snimanja. Pet od 20 koja prelaze punu minutu traje 10,1–10,8 s, od 20 kontrolnih nijedno.
- [upit4-dva-jezgra](dopunski-parovi/upit4-dva-jezgra/PLAN.md) i [upit4-isti-raspored](dopunski-parovi/upit4-isti-raspored/PLAN.md): blokovi od po tri načina. Za tabelu se koriste `obicno` i `sa`, pa dva izvršenja para ponekad razdvaja treće. CPU je zbir GAC-a i tri čvora regiona EU.
- Ćelija B je za dopunu ponovo podignuta, s istim podacima, verzijama i postavkama, ali na novim serverima.
- Snimanje uključuje brojanje redova, pa Citus isključuje direktno lokalno izvršavanje zadataka na koordinatoru, kao i pri `EXPLAIN ANALYZE`. Proba je bez snimanja pokazala nula, a sa snimanjem četiri zasebna procesa.

## Fajlovi

- [PROTOKOL.md](PROTOKOL.md), [DOPUNA-PRIJE-MJERENJA.md](DOPUNA-PRIJE-MJERENJA.md), [raspored.csv](raspored.csv) i [sql/](sql/) zaključani su prije prvog mjerenja ([sume](ZAKLJUCANO.json)).
- [izvrsenja.csv](izvrsenja.csv): jedan red po izvršenju. [rezultati.csv](rezultati.csv): medijani po upitu i uslovu.
- [skripte/](skripte/): raspored, izvršavanje i obračun. Služe za uvid u postupak. Pomoćne skripte s pristupom klasteru i sirovi tragovi nisu uključeni.

## Granice

- U svim parovima iz Tabele 5 bilo je isključeno regionalno zapisivanje planova putem modula `auto_explain`. U [dopunskoj provjeri rasporeda zadataka](dopunski-parovi/upit4-isti-raspored/PLAN.md) modul je na koordinatoru brojao redove bez zapisivanja planova. Ta izvedba ne ulazi u parove iz tabele. [Pregled postavki po ogledima](../../README.md#regionalni-auto_explain) objašnjava razlike među klasterima.
- A i B su različiti serveri. Njihova razlika nije čista mjera uticaja broja jezgara.
- Baza u B ima jezičku oznaku `en_US.UTF-8` umjesto `C.UTF-8`. To utiče samo na poredak redova u odgovoru. Podaci, verzije i oblik planova su isti.
- Opterećenje u C djeluje direktno na GAC, a ne na regione.
- „Razlika nije jasna" znači da se predznak razlike miješao. To ne dokazuje da troška nema.

U Odjeljku 6.2.2 navodi se i [zaseban ogled s četiri načina rada](../live-validacija/README.md).
Porast od 12,9% za veliki FDW tok i 11,0% za obradu na GAC-u izračunat je
prema bazi bez Citracera. Ti procenti ne ulaze u Tabelu 5.
