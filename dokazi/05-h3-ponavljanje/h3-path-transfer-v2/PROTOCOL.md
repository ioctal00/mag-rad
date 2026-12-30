# Retrospektivna projekcija završnog regionalnog modela

Odobren obuhvat: docs/todo/04-fix-flow.md u repozitoriju rada.
Ovo nije novi slijepi test niti zamjena izvornog H3 kriterija.
Protokol i ulazne kontrolne sume zaključavaju se prije ovog izračuna,
ali su podaci i raniji rezultati već poznati.

## Ulaz i postupak

- Svih 105 mjerenih snimaka, 21 stanje iz h3-controlled-panel-v2;
  zagrijavanja, piloti i kontrolni snimci ne ulaze u analizu.
- Postojeći indeks činjenica h1-feature-discovery-v2 određuje izvore.
  Hash svakog traga i korištene tabele mora biti provjeren. Isti skup
  hashova mora odgovarati službenom mjerenom H3 indeksu.
- Regionalna putanja izdvojena je istim kodom kao ranije. Obje grane
  moraju ostati zasebne. Nema pripisivanja zajedničkog rada niti imputacije.
- Šest koordinata i njihov redoslijed isti su kao freeze-v2. Koriste se
  postojeći ekstraktori, uključujući korekciju FDW odbacivanja.
- Zastarjeli ekstraktori koji prihvataju samo oznaku corpus dobijaju
  privremeni prikaz kopija s tom oznakom. Identiteti, podaci i hashovi se
  ne mijenjaju; izlaz i porijeklo uvijek ostaju h3. To ne dodaje trening podatke.
- Svaka regionalna putanja stanja zahtijeva pet jedinstvenih ponavljanja,
  stabilan identitet unutar stanja i svih šest poznatih koordinata.
  Nepodobna putanja ostaje u izvještaju s razlogom.
- Koordinatni medijani pet snimaka projektuju se kroz puni sačuvani
  model path-clustering-v2/model.json, njegov log1p, skalu i pet centara.
  Nema fitovanja, ponovnog izbora K, promjene formula ili kalibracije.
- Projekcija originalnih 936 trening redova mora vratiti sačuvana
  članstva i tvrde oznake; to provjerava implementaciju, ne generalizaciju.

## Poređenja i izvještavanje

- Osnovni uslov: 200.000 događaja, EU/US 50/50, dodano kašnjenje 0 ms.
  Svaka porodica ima dvije promjene svakog od tri faktora.
- Uparivanje po regionu dozvoljeno je samo nakon provjere da svaki
  snimak ima tačno jednu putanju za svaki od dva regiona. Više grana
  ne spaja se, nego zaustavlja ovaj panel-specifični postupak.
- Za svaku koordinatu prikazati izvornu vrijednost i simetrični pomak
  2|a-b|/(|a|+|b|), uz dvije opažene nule kao nulu.
- Za članstvo prikazati TVD = 0,5 sum_k |u_k-v_k| i promjenu dominantne
  oznake, posebno za FCM i K-means. Brojevi njihovih klastera nisu
  međusobno poravnati i ne porede se direktno.
- Ponavljanja dati kao referencu: TVD svakog snimka prema medijanskom
  profilu istog stanja. Nije nezavisna procjena dugoročne stabilnosti.
- Prikazati i izlazak iz opsega opaženog u treningu po koordinati.
  To je opis ekstrapolacije, ne dokaz OOD-a ili prag odbacivanja.
- Po faktoru prvo izvijestiti tri porodice i dva regiona, pa zbir.
  Regionalne odluke nisu nezavisni eksperimenti; nema p-vrijednosti.

## Granica zaključka

Nema novog praga prolaska. Opisni rezultat može biti nepromijenjeno
članstvo, promijenjeno članstvo ili nedostupna projekcija. Svaki ostaje
vidljiv. Izvornih 6/6, 6/6, 0/6 i naknadnih 18/18 ostaje nepromijenjeno.

Neuvrštene WAN vremenske mjere model ne može dokazano prepoznati.
Globalna regionalna neravnomjernost nije isto što i ISF unutar regiona.
H1 sedmokoordinatni test time ne postaje validacija šest koordinata.

Isporuka: sve putanje i razlozi dostupnosti, medijani stanja, uparena
poređenja, sažetak po faktoru/porodici, kontrolne sume i komanda reprodukcije.
Zaključak se ugrađuje u postojeći H3 Markdown dokument, ne u rukopis.
