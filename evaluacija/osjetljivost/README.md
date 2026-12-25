# Dopunske provjere osjetljivosti

Ovaj dodatak omogućava ponovni obračun tabela 17 do 20, 24 i 25, kao i provjere
mjerenja u Poglavljima 6 do 9. Uz razvojnu arhivu dostupni su i
[novi snimci u obliku tabela](lokalni-planovi/README.md) za 86 putanja
kojima je nedostajao plan lokalnog zadatka koordinatora.
Baza, pristup internetu i novi SQL ogledi nisu potrebni. Analize promjene
uzorka, izbora pokazatelja, praga i početnih vrijednosti su naknadne.
Izvorni protokoli i sačuvani rezultati ostaju neizmijenjeni.

## Ponoviti iz korijena paketa

Brza provjera koristi samo standardnu biblioteku Pythona 3.11 ili novijeg.
Čita manifest, ponovo računa prosjeke po familijama, provjerava broj
putanja i poredi rezultate s izvornim tabelama. Ne uči modele.

```sh
python3 evaluacija/osjetljivost/provjeri.py
python3 evaluacija/osjetljivost/lokalni-planovi/provjeri.py
```

Za ponovno učenje potreban je i NumPy. Referentni obračun je izveden uz
Python 3.12 i NumPy 1.26.4. Program radi s jednom računskom niti. Izlazni
direktorij mora biti nov. Posljednja naredba poredi svaku ćeliju 13
novih CSV tabela sa sačuvanim izlazima. Brojevi se pišu na devet decimala,
a za poređenje se koristi apsolutna tolerancija od 0,000000002.

```sh
python3 evaluacija/osjetljivost/ponovi.py novi-obracun
python3 evaluacija/osjetljivost/provjeri.py novi-obracun
```

## Mješovite putanje u Tabeli 17

U [pregledu ponavljanja](lokalni-planovi/mjesovite-ponavljanja.csv) svako
izvršenje ima četiri oznake. Redom označavaju regionalnu agregaciju,
`repartition` razmjenu, upise radnih čvorova i upise koordinatora.
Na svakoj od 201 mješovite putanje sva obilježja koja su označena kao
prisutna pojavila su se zajedno u barem jednom izvršenju.

Samo se na EU putanji iz familije `events:corpus:top_tenants` ponavljanja
razlikuju (`1010 1000`). U Tabeli 17 dovoljan je upis u jednom od dva
izvršenja. Ako se traži više od polovine ponavljanja, ostaje samo agregacija.
Ta familija više nema mješovitih putanja za ocjenu. Njene se putanje i
dalje koriste za učenje kada se provjeravaju druge familije.

[Ponovni obračun](lokalni-planovi/mjesovite.py) primjenjuje svaki prag
i pri učenju učestalosti i pri ocjeni. [Razlike MSE-a i 95% intervali](lokalni-planovi/mjesovite-prag.csv)
prikazani su za oba skaliranja na izvornoj arhivi i na oba obračuna iz
Tabele 20. Za tekst uz Tabelu 17 koriste se redovi `arhiva`. Pozitivna
razlika znači manju grešku K-meansa. Za ponavljanje je dovoljan NumPy
i novi izlazni direktorij.

```sh
python3 evaluacija/osjetljivost/lokalni-planovi/mjesovite.py novi-prag
```

## Izbor pokazatelja za H2

U Tabeli 17 oba algoritma koriste istih osam pokazatelja iz prvih pet
porodica makro-profila. [Dopunska provjera](lokalni-planovi/izbor.csv)
ispituje koliko zaključak zavisi od tog izbora. U svakom redu ocjenjuju
se ista četiri obilježja na 201 mješovitoj putanji iz 11 SQL familija.
Pojedinačno se izostavlja svaki od osam pokazatelja. Skale, centri i
učestalosti određuju se iznova bez izdvojene familije. Za obje metode
podjednako se vrednuju podjele na dvije, četiri i šest grupa.

- `arhiva` koristi izvorne putanje iz Tabele 17. Za svako od osam
  izostavljanja manju prosječnu grešku ima FCM pri robusnom skaliranju
  i K-means pri z-standardizaciji. Ove vrijednosti mogu se uporediti
  s redovima `FCM` i `KM` u [analizi po pokazateljima](rezultati/izostavljanje.csv).
- `sa_zadacima` koristi puni obračun iz Tabele 20. Pri izostavljanju
  ukupnog upisa radnih čvorova (`bez_Tw`) FCM ima manju prosječnu grešku
  i pri z-standardizaciji. Interval razlike tada obuhvata nulu.
- `uz_B_po_redu` na izvornoj arhivi dodaje devetu koordinatu iz
  protokola, logaritam jedinice uvećane za broj primljenih FDW bajtova
  po baznom redu. Pri robusnom skaliranju interval obuhvata nulu, a
  pri z-standardizaciji manju grešku ima K-means.

`razlika` je prosjek razlika MSE-a (FCM prema K-meansu) po familijama.
Negativan predznak ide u prilog FCM-u. Kolone `donja` i `gornja` daju
95% interval iz 2.000 ponovnih uzoraka familija za svako poređenje zasebno.
Ove su provjere istraživačke, bez korekcije za višestruka poređenja.
Za Tabelu 17 zadržan je izvorni prikaz `8D`.

Za [ponovno učenje](lokalni-planovi/izbor.py) dovoljni su NumPy, priložene
tabele i novi izlazni direktorij.

```sh
python3 evaluacija/osjetljivost/lokalni-planovi/izbor.py novi-izbor
```

## Tabela 20

U oba obračuna zadržana su izvorna mjerenja za 1.094 putanje i ista
[ponovljena izvršenja](lokalni-planovi/README.md) za preostalih 86.
U [ocjenama](lokalni-planovi/ocjene.csv) izabrati skalu `median_iqr`.
Redovi `bez_zadataka` daju uži zbir upisa koordinatora, a `sa_zadacima`
puni zbir. Lokalni zadaci izvršeni su u oba slučaja. Redovi `arhiva`
odnose se na svih 1.180 izvornih putanja. Njihove se ocjene nakon
zaokruživanja na preciznost Tabele 20 podudaraju s ocjenama užeg zbira.

| Blok | Dvije ocjene iz kolone `prosjek` | Red za razliku i interval | Prikaz |
| --- | --- | --- | --- |
| H1 | `omjeri` i `log` | `omjeri-log` | Pomnožiti sa 100 i zaokružiti na dvije decimale. |
| H2 | `FCM` i `KM` | `FCM-KM` | Zaokružiti na tri decimale. |

Za razliku i njen interval čitaju se `prosjek`, `donja` i `gornja` iz istog
reda. Razlike se računaju [po SQL familijama](lokalni-planovi/familije.csv)
prije zaokruživanja. [Postupak ponavljanja](lokalni-planovi/README.md)
koristi `lokalni-planovi/poredi.py`.

Dopunske provjere s izostavljenim putanjama ili iznosom upisa koordinatora
koriste izvornu arhivu. Sačuvane su zasebno za [H1](rezultati/h1.csv) i
[H2](rezultati/h2.csv).

## Prijem na dijeljenoj vezi

[Izvorni mrežni ogled](rezultati/veze.csv) obuhvata 36 izvršenja.
U dva snimka Q22 zbir po granama veći je od prijema na vezama za 229.804 B,
a u dva nepotpuna snimka Q17 manji je za 733.056 B. U tim slučajevima
za ukupan prenos vrijedi očitanje veze.

[Lokalna provjera](fdw-lokalno.csv) ponavlja Q22 tri puta i Q17 dva puta
na PostgreSQL-u 18.4 s istim SQL-om, tabelama SF1 i regionalnim rasponima
ključeva. Tri FDW veze vode do tri sheme na istom serveru. Svaka veza nosi
tri grane. Unutar jednog izvršenja veze su poredane po prijemu, a grane
unutar svake veze po broju bajtova. Redni brojevi ne označavaju regione.
Zbir je jednak prijemu na svakoj od 15 veza. SQL rezultat provjeren je
direktnim izvršenjem nad cjelovitim tabelama. Ova proba služi za provjeru
pripisivanja bajtova na GAC-u. Trajanja na distribuiranom klasteru i
snimanje planova regionalnih zadataka obrađuju se zasebno.

[Upute za pokretanje](../../citracer/tests/native/README.md) navode potrebne
ulaze za novu lokalnu probu. Za provjeru zbirova dovoljan je priloženi CSV.

## Šta se zna o zadatku bez plana

U 102 razvojna traga nalaze se 184 FDW grane s po jednim lokalnim zadatkom
koordinatora bez zasebnog plana. Na svakoj grani vanjski plan bilježi prijem
redova od zadatka preko veze prema istom serveru (`localhost`). Zahtjev na
toj vezi obrađuje [drugi proces PostgreSQL-a](https://www.postgresql.org/docs/18/tutorial-arch.html).
Njegovi upisi ne ulaze u brojač procesa koji je poslao zahtjev.

U [tabeli grana](planovi.csv) vide se dva izvora podataka o izvršenju.

- `primljeno_od_zadatka` prenosi vrijednost iz [Citusovog prikaza zadatka](https://github.com/citusdata/citus/blob/v14.0.1/src/backend/distributed/planner/multi_explain.c#L1088-L1108).
  U sva 184 slučaja ona je pozitivna. [Obračun na prijemu](https://github.com/citusdata/citus/blob/v14.0.1/src/backend/distributed/executor/tuple_destination.c#L103-L130)
  tom brojaču dodaje samo veličinu podataka primljenih preko veze.
  [Pri radu u istom procesu](https://github.com/citusdata/citus/blob/v14.0.1/src/backend/distributed/executor/tuple_destination.c#L267-L291)
  doprinos je nula. Iz prikazane veličine ne procjenjuje se broj upisanih blokova.
- `pid_zadatka` označava ishod poređenja s procesom vanjske naredbe. Na
  36 grana sačuvan je i događaj pokretanja zadatka. Na istom koordinatoru
  povezan je preko zajedničkog `global_pid` i otiska teksta zadatka.
  Svaki put su se dva lokalna identifikatora procesa razlikovala.
  Na preostalih 148 grana nema tog zapisa, pa se zaključak zasniva na prijemu redova.

Kolone `vanjski_blokovi` i `priprema_blokovi` daju očitanja iz dva korijena.
Njihov zbir odgovara [Citracerovom obračunu](../../citracer/src/citracer/analysis/coordinator_accounting.py)
i iznosu `T_c_bytes` iz inventara nakon preračunavanja po 8.192 bajta za blok.
Na osam grana vanjski plan sam prikazuje nulu, a priprema potvrđuje upis.
Na svakoj od 184 grane zbir je pozitivan i ima oznaku `partial`. Za zadatak bez
plana nije poznato koliko je blokova upisao, pa je zbir donja granica.
[Kontrolni upiti](../../citracer/tests/native/README.md) pokazuju šta se
događa kad se iz potpunog snimka izostave samo planovi zadataka.

## Zašto su upiti ponovljeni

Redovi iz [inventara](../../benchmarks/reprezentacije-v1/inventar/) povezuju
se prema paru `trace_sha256` i `path_id`. Unutar izvršenja i regiona grane se
poredaju prema `fdw_branch_id` pa `path_id`. Ponavljanja istog stanja, regiona
i rednog broja grane čine jednu putanju. Od 1.184 tako dobijene putanje
četiri imaju `W = R_g = C = 0`. Izostavljene su prije izrade vektora.
Na svim putanjama broj dohvata i kapacitet serija su pozitivni.

Nedostajući plan u bilo kojem ponavljanju označava putanju. Tako je
označeno 86 od 1.180 putanja, svih 74 s razmjenom i 12 od 1.106 ostalih.
Sve pripadaju skupu od 201 mješovite putanje. Već zabilježeni upisi
koordinatora pozitivni su u svih 86. Nedostajući plan može promijeniti
iznos, dok odgovor na pitanje je li upis zabilježen ostaje potvrdan.

Izdvajanjem potpunih putanja iz ocjene nestaju svi primjeri razmjene.
U [ponovljenom mjerenju](lokalni-planovi/README.md) ostaju zastupljeni
i ti primjeri. Za svako se novo izvršenje može izračunati koliko bi
blokova ostalo nevidljivo bez zasebnih planova. Stare vrijednosti i
provjere izostavljanjem putanja ostaju u ovom direktoriju.

Za opis grupa u Poglavlju 9, [prenos.py](prenos.py) primjenjuje sačuvane
centre oba modela na svih 1.180 z-standardizovanih putanja. Za svaku se
porede najbliži centar K-meansa i najveća pripadnost FCM-a. Među svih
720 mogućih uparivanja šest oznaka najveći broj podudaranja je 1.174.
Za ocjenu na izdvojenim SQL familijama modeli se uče zasebno.

Za obnovu izvornih grafova postaviti `A` na korijen raspakovane
[arhive](../../provenance/ARHIVA.md). Cjelina 08 čuva putanje
`source_relpath` za izvorne tragove ove provjere. Skripta provjerava SHA-256
nakon dekompresije i ponavlja obračun koordinatora za svaku granu.
[Ponovljena izvršenja](lokalni-planovi/README.md) su u cjelini 07.

```sh
A=/putanja/do/arhive
python3 evaluacija/osjetljivost/provjeri_planove.py "$A/08-inventar" planovi-provjera.csv
cmp planovi-provjera.csv evaluacija/osjetljivost/planovi.csv
```

## Isti upit uz promjenu mjesta agregacije, raspodjele i memorije

Upit LQ6 iz Tabele 18 sabira troškove otpreme po danu i prevozniku za pošiljke
teže od 12 kg. [SQL pogledi](../../benchmarks/reprezentacije-v1/live/setup_and_pilot.py)
spajaju pošiljke i otpreme po identifikatoru pošiljke. Otpreme su
raspoređene po broju otpremne serije ili po ključu spajanja. Za svaki
raspored postoje dvije izvedbe. Iznose sabira GAC ili regioni šalju
agregirane redove koje GAC sabira. Rezultat u sve četiri izvedbe ima
istih 2.639 redova, istih tipova i jednakog sadržaja u istom redoslijedu.

| Raspodjela otprema | Gdje se prvo sabira | Redovi prema GAC-u | FDW dohvati | Datoteke razmjene (B) |
| --- | --- | ---: | ---: | ---: |
| Po seriji | GAC | 78.594 | 81 | 6.253.260 |
| Po seriji | Regioni | 7.917 | 9 | 6.253.260 |
| Po pošiljci | GAC | 78.594 | 81 | 0 |
| Po pošiljci | Regioni | 7.917 | 9 | 0 |

Redovi, dohvati i bajtovi su zbirovi tri regiona po izvršenju. Svaki red
tabele ponovio se tri puta uz 64 MiB po operatoru na radnim čvorovima i
tri puta uz 64 KiB. Koordinatori su u oba slučaja imali postavku od 64 MiB.
U upitu LQ5, drugom upitu istog ogleda, promjena mjesta agregacije smanjuje
broj dohvata sa 69 na 18, a kolokacija uklanja 7.180.746 B datoteka.
U oba upita pri većem budžetu sve 24 putanje imaju istu dominantnu grupu
FCM-a. Pojedinačni stepeni pripadnosti mogu se razlikovati.

Za svaku izvedbu i region zatim se mijenja samo `work_mem` radnih
čvorova. Na LQ6 upisi se javljaju uz raspodjelu otprema po seriji,
bez obzira na mjesto agregacije. Kad su obje tabele raspoređene po
pošiljci, upisa nema ni uz manji budžet. Na LQ5 ima ih i pri regionalnoj
agregaciji kolociranih podataka.

| Upit | Parovi iste izvedbe i regiona | Pojavio se *disk spill* i promijenila se dominantna grupa | Bez upisa i bez promjene grupe |
| --- | ---: | ---: | ---: |
| LQ6 | 12 | 6 | 6 |
| LQ5 | 12 | 9 | 3 |

U svakom paru s promjenom grupe promijenila su se samo dva od osam
pokazatelja, ukupni i vršni upis radnih čvorova po baznom redu. Kod
ostalih parova svih osam vrijednosti ostalo je isto. Broj grupe poredi
se uvijek unutar istog modela. Ovaj nalaz opisuje dva ispitana upita.

[Kontrola prenosa](kontrola_prenosa.py) spaja [pojedinačna očitanja](prenos-grane.csv)
sa [putanjama](../podaci/putanje.csv) prema stanju i regionu. Za svaku
putanju uzima medijane tri ponavljanja. Na 144 logističke putanje u
panelu L2 provjerava i zasebne lokalne planove koordinatora. U 432 grane
postoji 621 takav plan. Pribrajanje njihovih upisa mijenja iznos na devet
putanja. Sva četiri odgovora po putanji ostaju ista. Uz sačuvane parametre
FCM-a greška po familijama prelazi sa 0,221564 na 0,221658.

U razvojnoj arhivi sve 74 putanje s razmjenom bilježe upis koordinatora.
U svakoj od šest naučenih grupa učestalost razmjene zato je manja ili jednaka
učestalosti upisa. Ponderisanjem istim nenegativnim pripadnostima taj se
odnos čuva. Na logistici svih 30 putanja s razmjenom ima nula upisa
koordinatora i nakon proširenog obračuna. Ista kombinacija postoji i na
36 putanja s novim kombinacijama mehanizama na sintetičkoj shemi (L1a i L1b).
Ona objašnjava zašto neke odgovore nije moguće vjerno dobiti iz ovih
grupnih učestalosti. Ukupna greška zavisi i od toga kojoj se grupi putanja
pridružuje. Ova naknadna provjera ne mijenja mjerila H2 ili H3.

Za svaku od tih 30 logističkih putanja može se odrediti donja granica
greške. Neka je $a$ procjena prisustva razmjene, a $b$ procjena prisustva
upisa koordinatora. Stvarni odgovori su $1$ i $0$, dok za procjene važi
$0 \le a \le b \le 1$. Čak i uz dva preostala odgovora bez greške,
srednja kvadratna greška po četiri odgovora na toj putanji iznosi barem

$$
\frac{(1-a)^2+b^2}{4}
\ge \frac{(1-a)^2+a^2}{4}
= \frac{1}{8}+\frac{(a-1/2)^2}{2}.
$$

Granica od **0,125 po putanji** mogla bi se dostići samo uz
$a=b=0{,}5$ i dvije preostale tačne procjene. Ona se odnosi na opis
pomoću ovih grupnih učestalosti na putanjama s tom kombinacijom mehanizama.
Zbirna ocjena za logističku shemu uključuje i ostale putanje te svakoj SQL
familiji daje jednaku težinu.

Za [ponovljeno učenje](prenos-ucenje.csv) iz §10.1.2 mijenja se i
razvojni skup. Redovi `arhiva` koriste izvorne putanje. Redovi
`bez_zadataka` i `sa_zadacima` koriste dva obračuna
[istih ponovljenih izvršenja](lokalni-planovi/README.md) za 86 putanja.
Preostalih 1.094 putanje su iste. Za svaki slučaj razvojna greška dobija
se izdvajanjem svake od 20 familija. Potom se na svim razvojnim podacima
iznova odrede skale, šest centara FCM-a i učestalosti. Na logistici se
primjenjuju bez prilagođavanja.

Uz puni obračun obje arhive greška na logistici iznosi 0,223553.
Smanjenje prema stalnoj procjeni iz razvojnih učestalosti iznosi 22,54%,
a porast prema razvojnoj grešci 0,17328. Pragovi su najmanje 40% smanjenja
i najviše 0,08 porasta. U svakoj od šest provjera po jedna je grupa
imala najveću pripadnost na svim putanjama LQ5 i LQ6 pri većem budžetu.
U svih šest slučajeva ponovljen je i opisani nalaz pri smanjenju memorije.

## Kada je korisno podijeliti bajtove brojem redova

U [48 spajanja](sirina-kljuca.csv) za §9.1 svaka od četiri SQL familije
ima tri obima podataka i četiri širine ključa u bajtovima (8, 32, 96 i 192).
Pri istom obimu promjena širine čuva bazni broj redova i SQL rezultat.
U familiji dnevnika veći skup s ključem od 8 B daje 1.449.408 B na
65.792 bazna reda, a manji s ključem od 192 B daje 898.496 B na 4.352 reda.
Omjer uključuje i ostale podatke u datotekama pa ne mjeri neposredno
dužinu ključa.

| Pitanje unutar iste familije | Ukupni bajtovi | Bajtovi po baznom redu |
| --- | ---: | ---: |
| Koji je ključ širi kad se i obim mijenja? | 94/144 | 144/144 |
| Koji je obim veći uz istu širinu? | 48/48 | 36/48 |

U [obračunu](sirina_kljuca.py) svaki par ulazi samo jednom. Parovi dijele
izvršenja. Ovo je opis redoslijeda mjera u kontrolisanom ogledu, odvojen
od AUROC ocjene H1.

**Napomena o izvoru.** Za veličinu datoteka koristi se kolona `D_rep_B`
iz [preraspodjela.csv](../../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/preraspodjela.csv).
U pomoćnom `obnova-m16-manifest.csv` kolone `drep_bytes_old` i
`drep_bytes_new` sadrže nule za svih 48 izvršenja. Zbir 192 pojedinačna
očitanja u svakom obnovljenom tragu odgovara koloni `D_rep_B`.
Izvorni manifest je sačuvan radi provjere povezivanja planova.

## Ponavljanje kontrola iz Poglavlja 9

Prve dvije naredbe koriste sačuvane podatke i standardnu biblioteku Pythona.
Opcija `--ucenje` koristi [zavisnosti evaluacije](../requirements.txt).

```sh
python3 evaluacija/osjetljivost/kontrola_prenosa.py
python3 evaluacija/osjetljivost/sirina_kljuca.py
python3 evaluacija/osjetljivost/kontrola_prenosa.py --ucenje > ponovljeni-prenos.csv
cmp ponovljeni-prenos.csv evaluacija/osjetljivost/prenos-ucenje.csv
```

Za obnovu pojedinačnih očitanja iz paketa snimaka potrebne su zavisnosti
Citracera i izvornog čitača inventara. `L1_L2` je korijen s poddirektorijem
`main/runs` prema [indeksu](../../dokazi/06-reprezentacije-v1/rezultati_live/LIVE_TRACE_INDEX.csv).
`O1` je korijen s poddirektorijem `runs` iz [popisa izvršenja](../../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv).
Skripte prvo provjeravaju kontrolne sume snimaka. U CSV-u grana `T_w`
je u bajtovima, a `vanjski`, `priprema` i `zadaci` u blokovima od 8 KiB.

```sh
A=/putanja/do/arhive
L1_L2="$A/04-grupisanje-i-reprezentacije-h2/prospektivni-panel-reprezentacije"
O1="$A/02-makro-profil-h1/kampanja-500"
python3 evaluacija/osjetljivost/izdvoji_prenos.py "$L1_L2" > grane.csv
cmp grane.csv evaluacija/osjetljivost/prenos-grane.csv
python3 evaluacija/osjetljivost/sirina_kljuca.py --arhiva "$O1" > sirina.csv
cmp sirina.csv evaluacija/osjetljivost/sirina-kljuca.csv
```

## Koliko je precizna zajednička vremenska osa

[Tabela za O1](satovi.csv) povezuje svako od 500 mjerenja s
[indeksom izvršenja](../../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv)
preko kolona `red` i `id`. Na osnovnom klasteru kontroler prije i poslije
upita bira najkraći [povratni put probne poruke](../../citracer/src/citracer/agent/client.py)
nakon odbijanja obrade na serveru. Polovina tog vremena daje procjenu
nesigurnosti pomaka. Za svaki aktivni koordinator uzima se veća od dvije
procjene, a za izvršenje najveća među tim koordinatorima (`maks_ms`).
Medijan iznosi 0,42 ms. Procjena se odnosi na osnovni klaster u Amsterdamu.

Među 14.853 segmenta zabilježeno je 769 prelaza između grana.
U 653 slučaja obje grane koriste isti monotoni sat na istom koordinatoru.
Tada se od početka sljedećeg segmenta direktno oduzima kraj prethodnog
u nanosekundama. U preostalih 116 prelaza grane pripadaju različitim serverima.
Njihove se oznake [prevode na sat kontrolera](../../citracer/src/citracer/core/clock.py).

Posljednja kolona daje najmanji razmak nakon odbijanja procijenjene
nesigurnosti oba očitanja granice. Samo kod različitih satova odbijaju
se i nesigurnosti njihovih pomaka prema kontroleru. Svi su tako izračunati
razmaci pozitivni. Ako u izvršenju nije bilo prelaza između grana, polje
ostaje prazno.

Za obnovu tabele potreban je direktorij kampanje O1 sa snimcima u `runs/`.
Skripta provjerava kontrolne sume arhiva iz indeksa prije čitanja snimaka.

```sh
A=/putanja/do/arhive
python3 evaluacija/osjetljivost/provjeri_satove.py "$A/02-makro-profil-h1/kampanja-500" satovi-provjera.csv
cmp satovi-provjera.csv evaluacija/osjetljivost/satovi.csv
```

## Kako čitati rezultate

[ponovi.py](ponovi.py) poziva [izvorne algoritme](../../benchmarks/reprezentacije-v1/cjevovod/)
za pripremu parova, skaliranje, učenje i račun intervala. U svakom koraku
izdvaja se cijela familija, pa se učenje i skaliranje provode na ostalim
familijama. Jedan red zbirne tabele daje prosjek po SQL familijama.
Svaka familija ima jednaku težinu. Intervali koriste 2.000 ponovljenih
izbora familija s vraćanjem i početnu vrijednost 2026. Pri poređenju se
uzorkuju razlike unutar familija. U datotekama s nastavkom
`_familije.csv` nalaze se pojedinačne vrijednosti.

| Uzorak | Učenje | Ocjena H1 | Ocjena H2 |
| --- | --- | --- | --- |
| `sve` | iz svih 1.180 putanja | 661 putanja iz 15 familija | 201 iz 11 |
| `samo_test_potpune` | kao u prvom redu | 551 iz 13 | 115 iz 9 |
| `potpune` | iz 1.094 s potpunijim zapisom | 551 iz 13 | 115 iz 9 |
| `bez_Tc` | svih 1.180 bez iznosa upisa koordinatora | 661 iz 15 | 201 iz 11 |

Brojevi u koloni učenja označavaju raspoloživi skup prije izdvajanja
testne familije. U H1 se zadržavaju izvorni ispravljeni parovi s oba
dostupna člana i familije koje imaju obje vrste parova. Tako uz 86
označenih ispadaju još 24 putanje. U H2 se greška računa za svaki od
2, 4 i 6 centara zasebno, pa se tri greške usrednjavaju. U skupu od
115 putanja više nema nijedne od 74 putanje s *repartition* razmjenom. Poređenje
pokazuje osjetljivost na izbor uzorka, a ne procjenu nepoznatog iznosa upisa.

| Rezultati | Tumačenje |
| --- | --- |
| [H1](rezultati/h1.csv) | AUROC na skali od 0 do 1. Razlika `omjeri-log` je pozitivna kada omjeri bolje razdvajaju parove. |
| [H1 po obilježjima](rezultati/h1_mehanizmi.csv) | Tabela 25. Svaki red daje jedan AUROC po SQL familiji, za drugu vrstu para s promjenom samo navedenog obilježja. Oznaka `sve` u koloni `mehanizam` vraća osnovne parove s bilo kojom promjenom. |
| [H2](rezultati/h2.csv) | MSE. Negativna razlika `FCM-KM` ide u prilog FCM-u. `KM_meko` zadržava centre i učestalosti K-meansa. `FCM_u2` uči učestalosti uz težine jednake kvadratima pripadnosti i koristi obične pripadnosti za novu putanju. |
| [Pragovi](rezultati/pragovi.csv) | Tri odgovora čitaju se iz pozitivnih brojača. Za regionalnu agregaciju mijenja se samo prag faktora redukcije. Prosjek po putanji i prosjek po familiji različite su ocjene. |
| [Pokazatelji](rezultati/izostavljanje.csv) | Naziv u koloni `uzorak` kaže šta je uklonjeno. Uz `sve` se zadržava svih osam pokazatelja. Tabelu 24 daje `zscore`, `FCM_sve_K6` i `promjena_FCM_sve_K6`. Pozitivna promjena znači da je model bez pokazatelja slabiji. |
| [Početne vrijednosti](rezultati/inicijalizacije.csv) | Svaki broj od 101 do 110 pokreće jedno zasebno učenje po koraku i broju grupa. U glavnom postupku bira se najmanja vrijednost funkcije cilja među deset pokretanja. Kod K-meansa prvo se prednost daje manjem broju praznih grupa. |
| [Prenos](rezultati/prenos.csv) | [Proračun](prenos.py) koristi svih 20 razvojnih familija kroz unakrsnu provjeru i osam novih uz fiksni model iz [podataka](../podaci/). Razlika MSE po pitanju dijeli se sa četiri. Četiri doprinosa zajedno daju ukupan porast. |
| [Trošak](rezultati/trosak.csv) | Glavni i dopunski parovi posebno i zajedno, uz 10.000 ponovljenih izbora parova unutar svake serije. |
| [Veze](rezultati/veze.csv) | Poređenje prijema na TCP vezi i zbira po granama za 36 izvršenja s pokrivenim vezama. Potpunost traga je odvojena oznaka. |
| [Fragmenti](rezultati/fragmenti.csv) | Veličine datoteka po odredištu za pet parova i dva ponavljanja. Stvarni promet među serverima zahtijeva zasebno mjerenje. |

[Razdvajanje po obilježjima](razdvajanje.py) direktno broji sve poretke
unutar svake familije. Kada se izdvaja po jedno obilježje, preostala tri
moraju biti jednaka na svim putanjama oba para. Zato se četiri ograničena
presjeka ne sabiraju u ukupan broj parova. Za Tabelu 25 izabrati
`uzorak=sve`, `skala=median_iqr`, grupisati po `mehanizam` i usrednjiti
kolone ocjena preko familija. Kolona `razliciti` se sabira. Kolona
`tri_znaka` poredi samo prisustvo datoteka razmjene i dvije vrste upisa
prije skaliranja. `DRF` koristi samo prvu koordinatu vektora omjera.
U presjeku potpunih putanja nema poređenja po razmjeni.

Za provjeru H3 koja razlikuje 33 stanja s razdvojenim rasponima od 36
stanja s nižim medijanom koristi se [tabela stanja](../h3-odgovori/stanja.csv).
Izvori za ostale kontrole navedeni su u [mjerenja.py](mjerenja.py).
