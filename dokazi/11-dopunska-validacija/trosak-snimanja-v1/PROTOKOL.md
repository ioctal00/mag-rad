# Trošak snimanja: protokol ogleda

Odobreno 15. 12. 2026. Ovaj protokol ima prednost nad ranijim `local/trosak-snimanja-plan/PLAN.md` i `POSTUPAK.md`. Oni ostaju korisni za operativne detalje (provjere, obnova, izmjene runnera), ali njihov upit S, dvije serije i pravilo „6 od 8" se ne koriste.

## Pitanje

Koliko snimanje produžava upit i zavisi li to od vrste posla?

## Glavni zahtjev

Ogled mora biti metodološki čist i objašnjiv u dvije-tri jednostavne rečenice u inženjerskom radu. Unutar svakog poređenja mijenja se **samo snimanje** (isključeno ili uključeno). Klaster, podaci, SQL, postavke, verzija ekstenzije, klijent i način mjerenja vremena isti su u oba slučaja. Ekstenzija je učitana i kad je snimanje isključeno.

## Upiti

| Fajl u `sql/` | Šta pokriva |
| --- | --- |
| `1-regionalno-brojanje.sql` | posao ostaje u regionima, GAC prima dva broja |
| `2-fdw-tok.sql` | mnogo redova putuje do GAC-a |
| `3-gac-obrada.sql` | isti tok kao upit 2, uz dodatno računanje na GAC-u |
| `4-nekolocirano-spajanje.sql` | workeri međusobno razmjenjuju redove |

## Raspored

- Prije mjerenja po jedno zagrijavanje u oba načina za svaki upit. Ne ulazi u rezultat.
- Osam krugova. U svakom krugu svaki od četiri upita izvrši se jednom bez snimanja i jednom sa snimanjem, jedno odmah iza drugog.
- U neparnim krugovima prvo ide izvršenje bez snimanja, u parnim ono sa snimanjem.
- Ukupno po uslovu: 64 mjerena izvršenja i 8 zagrijavanja.

## Uslovi

Isti ogled ponavlja se u tri uslova. Drugi i treći razlikuju se od prvog u jednoj stvari.

| Uslov | Razlika |
| --- | --- |
| A. Osnovni klaster | polazni uslov, 1 vCPU po čvoru (EU, US i GAC) |
| B. Dva jezgra | ćelija `eu-us-gac-2c`, 2 vCPU po čvoru, isti podaci i ista verzija softvera |
| C. Opterećen klaster | osnovni klaster uz stalno, jednako pozadinsko opterećenje četiri klijenta u oba načina |

Redoslijed izvođenja je A, C, B. Uslov A mora sam za sebe biti potpun i upotrebljiv. C ili B se izostavlja, uz zapisan razlog, ako se ne može izvesti čisto. Ne dodavati nove uslove, upite ni postavke.

## Pravila

1. Protokol, SQL i raspored zaključati (SHA-256) prije prvog mjerenja. Probno izvršenje smije poslužiti samo za provjeru da upit radi, da se trag snima i da rok nije prekratak. Ako SQL ili granica moraju da se promijene zbog stvarnog stanja podataka, to uraditi i zapisati prije zaključavanja.
2. Regionalni `auto_explain` isključen je u svim uslovima i oba načina, a na kraju vraćen na zatečeno stanje.
3. Koristi se instalirana verzija ekstenzije s osnovnog klastera. Na ćeliju ide ista.
4. Trajanje se mjeri istim klijentom, od pokretanja SQL-a do primljenog cijelog odgovora. Slanje zahtjeva kontroleru i sklapanje traga nisu dio trajanja, ali se to vrijeme zapisuje posebno.
5. Uz svaki par: isti SQL odgovor u oba načina. Uz svako snimljeno izvršenje: potpun i ispravan trag bez izgubljenih događaja.
6. Neuspjelo izvršenje se čuva i prijavljuje. Ponavlja se cijeli par, najviše jednom. Spora izvršenja se ne odbacuju.
7. Objavljuju se sva četiri upita u svakom izvedenom uslovu, bez obzira na ishod.

## Obračun

Za svaki upit i uslov: medijan trajanja bez snimanja, medijan sa snimanjem, medijan razlike unutar para (ms i %), najmanja i najveća razlika i broj parova u kojima je snimljeno izvršenje bilo sporije. Bez dodatne statistike. Ako se predznak razlike miješa, zaključak je „razlika nije jasna", a ne „nema troška".

## Predaja

U ovaj direktorij: `izvrsenja.csv` (jedan red po izvršenju), `rezultati.csv`, `REZULTATI.md` (kratak, jedna glavna tabela, šta je odstupilo od protokola, stanje klastera poslije), skripte, dokazi početnog i završnog stanja i `SHA256SUMS`. Tajne se ne zapisuju.
