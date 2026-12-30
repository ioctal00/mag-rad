# Koliko na H1 i H2 utiču lokalni zadaci koordinatora

U [izvornoj arhivi](../planovi.csv) vidi se da je regionalni koordinator
primio redove sa svog servera. Nedostaje plan zadatka koji je te redove
poslao. Podatak o prijemu ne govori koliko je taj zadatak upisao
privremenih blokova. Zato su upiti ponovljeni.

U sva 102 izvršenja SQL rezultat odgovara izvornom. Na 184 grane
Citracer je povezao 776 lokalnih planova koordinatora. Svih 86 putanja
zadržalo je iste odgovore na četiri pitanja o agregaciji, razmjeni i
upisima na radnim čvorovima i koordinatoru. Na svakoj se povećao
izmjereni iznos upisa koordinatora kad su u zbir uključeni i lokalni
zadaci.

Udio tih zadataka u punom zbiru izračunat je zasebno za svaku putanju
kao `razlika / sa_zadacima`. Među 74 putanje s razmjenom medijan udjela
iznosi **65,1%**, a među 12 putanja bez razmjene **1,4%**. Ove dvije
grupe obuhvataju različite SQL upite i profile podataka.

[Pregled 86 putanja](putanje.csv) povezuje stanje i region s izvornim
iznosom upisa te s dva obračuna istog novog mjerenja. Vrijednosti su
u blokovima po 8.192 B. Kolone imaju sljedeće značenje.

| Kolona | Šta se računa |
| --- | --- |
| `arhiva` | Medijan poznatih upisa u izvornoj seriji. |
| `bez_zadataka` | U novoj seriji zbroje se samo vanjski plan i priprema, pa uzme medijan ponavljanja. |
| `sa_zadacima` | U istim snimcima pribroje se zasebni lokalni planovi prije računanja medijana. |
| `razlika` | Razlika posljednja dva medijana. Tako se izdvaja doprinos zasebnih planova. |

## Primjer iz dva ponavljanja

Upit rangira korisnike regiona EU po zbiru vrijednosti događaja.
U [izvršenjima](izvrsenja.csv) `t051` i `t052` vraća ista 23 reda
kao u prvobitnoj seriji. U oba nova snimka očitani su ovi iznosi.

| Korijen plana na koordinatoru | Upisani blokovi |
| --- | ---: |
| Vanjski plan | 0 |
| Pripremni podplan | 1.700 |
| Četiri lokalna zadatka spajanja particija | 3.741 |
| Završni lokalni zadatak | 1.700 |
| **Zbir** | **7.141** |

Dva korijena s po 1.700 blokova pripadaju različitim izvršenjima.
Završni zadatak radi u drugom procesu. U [popisu zadataka](zadaci.csv)
vide se njegov identifikator procesa i zasebni planovi za particije
0, 3, 6 i 9. Priprema je završila prije mjerenja vanjskog plana.
Svaki broj u tabeli odnosi se na jednu izvedbu upita. Ponavljanja se
međusobno ne sabiraju.

## Od SQL upita do regionalne putanje

Šest pitanja obuhvata 19 SQL tekstova u 48 stanja. Upit u pojedinom
stanju može otvoriti po jednu granu prema više regiona. Svaki region
daje jednu putanju nakon objedinjavanja ponavljanja.

| Izvedbe | Stanja | Ponavljanja po stanju | Izvršenja | Grane | Putanje |
| --- | ---: | ---: | ---: | ---: | ---: |
| Nekolocirano spajanje | 42 | 2 | 84 | 148 | 74 |
| Regionalno sabiranje | 6 | 3 | 18 | 36 | 12 |
| **Ukupno** | **48** | | **102** | **184** | **86** |

- U [popisu izvršenja](izvrsenja.csv) `izvor_sha256` vodi do `trace_sha256`
  u [inventaru](../../../benchmarks/reprezentacije-v1/inventar/).
  `novi_gz_sha256` označava komprimiranu datoteku ponovljenog izvršenja.
  `sql_sha256` vodi do [izvršenog teksta i postavki](upiti.json).
  Kod 82 izvršenja u poređenje rezultata ulazi i redoslijed redova.
  Kod preostalih 20 poredi se sadržaj uz očuvanje broja ponavljanja
  svakog reda, nezavisno od redoslijeda.
  [Postavka mjerenja](ulazi/README.md) navodi generatore, verzije,
  raspodjelu podataka, topologiju i redoslijed.
- [Grane](grane.csv) se povezuju s izvornim planovima preko izvornog
  traga i oznake `izvorna_grana`. Novi zadaci vezuju se za par `oznaka`
  i `region`. Prazna `particija` označava završni lokalni zadatak.
  Particija 0 je važeća oznaka. Brojači s nastavkom `_bytes` dati su u
  bajtovima, a `vanjski`, `priprema`, `zavrsni`, `spajanja` i `ukupno` u
  blokovima.
- [Obračun iz tragova](izdvoji.py) provjerava otisak i broj redova SQL
  rezultata, djelotvorne postavke, tačnost brojača u odnosu na prikazani
  prosjek te veze planova i zadataka. Poredi korijene stvarnih planova s
  [Citracerovim obračunom](../../../citracer/src/citracer/analysis/coordinator_accounting.py).
  Za nekolocirano spajanje provjeravaju se i sve particije na radnim čvorovima
  i na koordinatoru. Ugniježđeni poziv koji je već obuhvaćen roditeljskim
  brojačem ne daje novi član zbira.

## Kako su ponovljene ocjene

Ovo je naknadna provjera uticaja lokalnih planova. Izvorni ishodi bili
su poznati prije ponavljanja. Uključene su sve putanje iz arhive kojima
je nedostajao plan lokalnog zadatka koordinatora. Probna izvršenja služe
provjeri instrumentacije i nisu uključena u ove tabele.

U svakoj provjeri ostaje 1.180 razvojnih putanja. Za 86 putanja
preuzimaju se brojači ponovljenih izvršenja. Za preostale 1.094 izvorni
ulazi ostaju isti. Omjeri se računaju u svakom izvršenju, a potom se
za svaku koordinatu uzima medijan. Za preračunavanje upisa po redu
koristi se odgovarajući broj baznih redova tog izvršenja.

| `obracun` u [ocjenama](ocjene.csv) | Ulazi |
| --- | --- |
| `arhiva` | Izvorni razvojni skup, uključujući donje granice. |
| `bez_zadataka` i `sa_zadacima` | Dva obračuna novih tragova. Razlikuju se samo po upisima zasebnih lokalnih planova. |
| `ucinak_zadataka` | Razlika ocjena u prethodnom redu, puni obračun umanjen za obračun bez zasebnih zadataka. |
| `samo_Tc_bez` i `samo_Tc_sa` | Dodatna kontrola. Zamjenjuje se cijeli iznos upisa koordinatora jednom od dvije nove vrijednosti, uz sve ostale brojače iz arhive. |
| `ucinak_samo_Tc` | Razlika ocjena pri zamjeni samo tog iznosa. |

I uz iste podatke može se promijeniti broj redova iz skenova. Na šest
od 36 grana regionalnog sabiranja tabela `events` dala je isti broj
redova, a kroz `fixed_users` se prošlo jednom ili dvaput više. Svaki
dodatni prolaz kroz tu tabelu dao je još 8.000 redova. Zbog toga se
doprinos lokalnih planova procjenjuje unutar nove serije. Vrijeme
izvršenja s lokalnog računara ne koristi se u tom poređenju.

U oba obračuna provjeravaju se iste četiri oznake mehanizama prije
primjene izvornog izbora parova. Za H1 ostaje 661 putanja iz 15 familija.
Ocjene AUROC su u rasponu od 0 do 1. Razlika `omjeri-log` se za prikaz
u procentnim poenima množi sa 100. Za H2 ostaje 201 mješovita putanja iz
11 familija. Negativna razlika `FCM-KM` znači nižu grešku FCM-a.

Za svaku izostavljenu SQL familiju iznova se uče skale i grupe na
ostalim familijama. Zadržani su izvorni brojevi grupa 2, 4 i 6, početne
vrijednosti generatora od 101 do 110 i eksponent `m = 2`. Svaka familija
u prosjeku ima jednaku težinu. Razlike se prvo izračunaju
[unutar familije](familije.csv). Interval od 95% dobija se iz 2.000
uzoraka familija s vraćanjem, s početnom vrijednošću 2026.
Učinak na razliku dvije metode računa se upareno, prije usrednjavanja.
Izvorni modeli korišteni pri prenosu na logističku shemu ostaju sačuvani.

## Ishod

U svakom redu sljedeće tabele ista su izvršenja obračunata bez zasebnih
zadataka i s njima. Za H1 se od AUROC-a omjera oduzima AUROC
logaritmovanih brojača, a za H2 od greške FCM-a greška K-meansa.
Posljednja kolona daje promjenu te razlike nakon uračunavanja zadataka
i njen 95% interval po familijama.

| Provjera | Bez zadataka | Sa zadacima | Uparena promjena [95% interval] |
| --- | ---: | ---: | ---: |
| H1, robusno, procentni poeni | −10,030 | −9,936 | +0,095 [+0,029, +0,173] |
| H1, z-standardizacija, procentni poeni | +1,059 | +1,084 | +0,025 [−0,015, +0,070] |
| H2, robusno, MSE | −0,0093 | −0,0074 | +0,0019 [−0,0028, +0,0080] |
| H2, z-standardizacija, MSE | +0,0136 | +0,0259 | +0,0123 [−0,0078, +0,0372] |

Pri robusnom skaliranju puni obračun blago smanjuje prednost
logaritmovanih brojača. Oni i dalje imaju viši AUROC. Za H2 interval
razlike grešaka pri punom obračunu obuhvata nulu uz oba skaliranja.
Isti zaključci vrijede i u kontroli u kojoj se mijenja samo iznos
upisa koordinatora. Brojevi u tabeli zaokruženi su nakon izračuna.

## Ponoviti iz korijena paketa

Brza provjera koristi samo Python 3.11 ili noviji.

```sh
python3 evaluacija/osjetljivost/lokalni-planovi/provjeri.py
```

Za ponovno učenje dovoljni su priloženi CSV-ovi i NumPy. Referentni
obračun koristi Python 3.12 i NumPy 1.26.4. Izlazni direktorij mora biti nov.

```sh
python3 evaluacija/osjetljivost/lokalni-planovi/poredi.py ocjene-lokalnih-planova
python3 evaluacija/osjetljivost/lokalni-planovi/provjeri.py ocjene-lokalnih-planova
```

[Arhiva snimaka](../../../provenance/ARHIVA.md) sadrži datoteke od
`t001.json.gz` do `t102.json.gz` u cjelini 07. Uz zavisnosti Citracera
mogu se iz njih obnoviti ulazne tabele. Postaviti `A` na korijen
raspakovane arhive i izabrati novi izlazni direktorij.

```sh
A=/putanja/do/arhive
python3 evaluacija/osjetljivost/lokalni-planovi/izdvoji.py "$A/07-nova-mjerenja/lokalni-planovi/tragovi" novi-izvodi
for ime in grane zadaci putanje; do
    cmp "novi-izvodi/$ime.csv" "evaluacija/osjetljivost/lokalni-planovi/$ime.csv" || exit 1
done
```
