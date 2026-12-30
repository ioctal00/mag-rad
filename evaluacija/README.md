# Evaluacija rezultata rada po hipotezama (H4, H1, H2 i H3)

Svaka od četiri bilježnice polazi od konkretnog primjera i ponavlja analizu
za jednu hipotezu. Makro-profil opisuje cijelo izvršenje upita. Brojčano
poređenje prikaza za H1 i grupisanje za H2 koriste regionalne putanje.
[Revizija eksperimenata](../dokazi/08-revizija/README.md) opisuje kako su za
H1 sastavljeni parovi putanja iz 15 SQL familija. Kada se oznake mehanizama
razlikuju, obim, kašnjenje i veličina dohvata moraju biti isti.

[Katalog upita](../benchmarks/KATALOG-UPITA.md) sadrži SQL tekstove.
Paket [`h3-odgovori`](h3-odgovori/README.md) povezuje pitanja i ishode s 378
mjerenja iz sintetičkog, logističkog i WAN ogleda.

Za provjeru konkretnog rezultata najkraći put je [pregled izvora po
tabelama](../provenance/README-paket-provjere.md). Naredba
`python3 evaluacija/primjeri.py` iz korijena paketa ponavlja sljedeće primjere.

- **Odjeljak 6.2.2.** U [kontrolnoj probi](raspored-zadataka/) nekolocirano
  spajanje na dvojezgrenom klasteru izvršeno je jednom po postavci.
  Uobičajeno izvršavanje (`obicno`) poredi se s brojanjem redova po operatoru
  bez zapisivanja plana (`raspored`) i snimanjem traga (`sa`). U sva tri
  slučaja SQL rezultat odgovara očekivanom. U [postupku uzorkovanja](../dokazi/11-dopunska-validacija/trosak-snimanja-v1/dopunski-parovi/upit4-isti-raspored/mjeri4r.py)
  funkcija `proba` čita `pg_stat_activity` na koordinatoru EU. U polju
  `uzorci` uz vrijeme stoje dva broja razdvojena znakom `|`. Prvi obuhvata
  aktivne procese Citusa čiji SQL tekst sadrži `JOIN`, a drugi sve aktivne
  procese s prefiksom `citus_internal`. Maksimum drugog broja po postavci
  iznosi 0, 4 i 4. Kratke aktivnosti između dva očitanja mogu ostati
  nezabilježene. Ova tri izvršenja ne ulaze u parove za Tabelu 5.
- **Slika 33.** Uz šest izvršenja u [izvornom izvozu](../dokazi/12-makro-profil-i-prenos/h1-mikro-panel/sazetak.json)
  priložena su [očitanja po regionu](memorija-gac.csv). Ključ `trag` odgovara
  polju `trace_sha256`. Prva tri broja nakon regiona su blokovi vanjskog plana,
  pripreme međurezultata i lokalnih zadataka, a `B` su primljeni bajtovi.
  Izvorno polje `F5.coordinators` obuhvata vanjski plan i zadatke. Za puni
  obračun dodaje se zasebna priprema. U prvom izvršenju region EU ima
  892 + 18.778 + 892 bloka, a US 1.840. Zbir je 22.402 bloka po 8.192 B,
  odnosno 183,52 MB. Za svaku postavku slika prikazuje izvršenje sa srednjim
  trajanjem korijena od tri izmjerena. Svaki dio trajanja pripada istom
  izvršenju. Medijani pojedinačnih mjera računaju se zasebno za tekst.
- **Odjeljak 9.1.** Na dvije EU putanje iz familije `tenant_point_rollup`
  svih 200 baznih redova emitovao je po jedan radni čvor. Ispis pokazuje
  koji je to čvor na svakoj putanji i koliko se od osam pokazatelja podudara.
- **Odjeljak 9.2.** Na 1.180 razvojnih putanja zasebno se porede oznake
  razmjene i upisa na dva sloja s odgovarajućim pokazateljima po baznom redu.
  Pozitivna vrijednost u sva tri slučaja daje istu oznaku kao provjera
  prisustva mehanizma u barem polovini ponavljanja. Za četvrtu oznaku,
  regionalnu agregaciju, koristi se izvršeni plan.
- **Tabela 15 i Slika 41.** Iz [sačuvanih centara](podaci/fiksirani_model.json) računaju
  se pripadnosti svih 1.180 putanja. Ispis daje veličinu grupa, medijan
  dominantne pripadnosti, broj putanja sa svakim mehanizmom i podudarnost
  s K-meansom nakon uparivanja oznaka. Medijani osam pokazatelja računaju se
  prije logaritmovanja i skaliranja, na putanjama iste dominantne grupe.
- **Slika 37 i Tabele 14 i 16.** Za EU putanju izdvojena je cijela familija
  `events:corpus:joined_event_summary`. Skale i centri ponovo se uče samo
  na ostalih 19 familija. [Program](primjeri.py) za svaki od četiri
  mehanizma ispisuje očitanje iz traga i procjene K-meansa i FCM-a.
  Greška se računa prije zaokruživanja. Tabela prikazuje robusno skaliranje
  (`median_iqr`), a primjer ispod nje z-standardizaciju (`zscore`).

Za ponovno izdvajanje podataka za Sliku 33 iz izvornih tragova koristi se
`python3 evaluacija/primjeri.py --tragovi PUTANJA`. Pod tom putanjom mora
biti direktorij `runs/` s datotekama `trace.json` iz šest izvršenja.
Program provjerava identitet svakog traga i daje sadržaj datoteke
`memorija-gac.csv` na standardnom izlazu. Za redovni obračun iz priloženih
tabela ti tragovi nisu potrebni.

## Pregled četiri hipoteze

Analitički SQL upit u ovom okruženju prolazi kroz globalni analitički čvor
(**GAC**), regionalne Citus koordinatore i workere, pa nijedan čvor sam ne vidi
cijelo izvršenje. Alat Citracer spaja tragove sa svih slojeva u jedinstvenu
sliku, a četiri bilježnice provjeravaju četiri redom povezana pitanja:

| Bilježnica | Hipoteza i istraživačko pitanje | Ishod | Glavni nalaz |
| --- | --- | --- | --- |
| [`01_h4_skriveni_rad.ipynb`](01_h4_skriveni_rad.ipynb) | **H4** Šta ostaje skriveno iza malog izlaza prema GAC-u? | potvrđena | Izlaz od 0,7 do 65,0 kB (najviše 64 KiB, odnosno 13,1 do 65,0 kB za parove spajanja) skriva 31,5 do 100,2 MB datoteka razmjene u regionu i promjenu balansa u 12 od 13 parova |
| [`02_h1_profil_omjera.ipynb`](02_h1_profil_omjera.ipynb) | **H1** Čuvaju li omjeri sliku izvršenja pri rastu obima i kašnjenja? | djelimično podržana | U razvojnom AUROC testu (`O7`, Tabela 22) omjeri nadmašuju sirove brojače, ali pri robusnom skaliranju logaritmovani brojači vode (`97,43%` prema `87,40%`). U odvojenom 11D panelu bez privremenog upisa (`dokazi/07`) tačnost iznosi `97,9%` prema `48,6%` pri četverostrukom rastu obima |
| [`03_h2_prototipovi.ipynb`](03_h2_prototipovi.ipynb) | **H2** Čuva li meka dodjela opis mješovite putanje bolje od tvrde? | nije potvrđena | Razlika MSE između FCM-a i K-meansa iznosi `−0,009` uz robusno skaliranje i `+0,014` uz z-standardizaciju. Oba intervala obuhvataju nulu. Izravno očitanje iz vektora daje `0,034` po familijama i `0,058` po putanjama. |
| [`04_h3_prenos_i_granice.ipynb`](04_h3_prenos_i_granice.ipynb) | **H3** Ponavljaju li se obrasci kada se promijene obim, raspodjela i WAN kašnjenje? | nije potvrđena prema protokolu | Nakon [povezivanja planova po particijama](h3-odgovori/particije.csv) režim je očuvan u 14 od 15 poređenja. U S4 se mijenja operator i omjer odstupa više od 2%. Puni režim zadržalo je 7 od 16 logističkih izvedbi u svim stanjima u kojima su ispitane. U [naknadnoj analizi iz Tabele 12](h3-odgovori/README.md) regionalna agregacija smanjila je broj dohvata i FDW čekanje u svih 40 parova. U 33 para i klijent je čekao kraće. |

Sve četiri bilježnice sačuvane su sa stvarnim izlazima (tabele i 16 ugrađenih
PNG grafikona i dijagrama), pa su odmah čitljive bez ponovnog pokretanja. Pored
završnih rezultata iz rada, svaka bilježnica sadrži i kratke prikaze naivnih
ili neuspjelih pokušaja (kolizija globalnog vektora, slučaj `IQR = 0`,
fizički isključene ćelije i geometrijska zamka raspodijeljenih stepena
pripadnosti) koji jasno ilustruju zašto konačni postupak ima upravo takve
granice.

## Naknadne provjere iz Poglavlja 6 do 10 i Priloga A

[Dodatak za provjeru osjetljivosti](osjetljivost/README.md) sadrži
pojedinačne i zbirne ocjene i skriptu za ponovno učenje.
[Obračun po granama](osjetljivost/planovi.csv) pokazuje koji su upisi
koordinatora poznati kada nedostaje plan lokalnog zadatka. [Vremenska
očitanja](osjetljivost/satovi.csv) daju procjene nesigurnosti pomaka satova
u 500 izvršenja. Za brzu provjeru sačuvanih vrijednosti iz korijena paketa pokrenuti
`python3 evaluacija/osjetljivost/provjeri.py`.

Iz [izvornih tragova](osjetljivost/README.md#gdje-su-nastali-upisi-i-koliko-redova-daje-svaki-čvor)
mogu se ponoviti poređenja upisa po čvorovima i raspodjele redova na dva
i šest radnih čvorova. [Provjere iz tabela](osjetljivost/README.md#dodatna-poređenja-iz-sačuvanih-tabela)
obuhvataju i poređenje troška snimanja s brojanjem redova, parove iznad
granice priliva za H4 i trajanja čitanja i osvježavanja pogleda.

Uz Tabelu 17 [provjera po ponavljanjima](osjetljivost/README.md#mješovite-putanje-u-tabeli-17)
pokazuje koji su se mehanizmi pojavili u istom izvršenju i kako stroži
prag mijenja izbor mješovitih putanja za H2.
Zasebna [provjera obuhvata](osjetljivost/README.md#obuhvat-razvojnog-skupa-i-druge-sql-familije)
prati put od 1.216 izvršenja do 11 familija za ocjenu H2. Gotovi modeli
zatim se primjenjuju na 217 mješovitih putanja iz drugih familija.
Te putanje nisu dodane razvojnom skupu.

[Grupisanje cijelih epizoda](osjetljivost/README.md#grupisanje-cijelih-epizoda)
povezuje sve grane upita s upisima na GAC-u. To je zasebna provjera na
istim mjerenjima. U [ogledima s dohvatanjem podataka](osjetljivost/README.md#vrijeme-između-dohvata)
koriste se i vremenski zapisi pojedinačnih poziva na koordinatoru.

Za [Tabelu 25](osjetljivost/README.md#tabela-25) ista su ponovljena
izvršenja obračunata dvaput. Uži zbir izostavlja upise lokalnih zadataka
koordinatora, a puni ih uključuje. [Pregled po putanjama](osjetljivost/lokalni-planovi/putanje.csv)
vodi do pojedinačnih snimaka i izvornih upita.
Tabela 24 pokazuje doprinos pojedinačnih pokazatelja. U Tabeli 23
razdvojena su poređenja prema tome koje se od četiri obilježja razlikuje.

Za primjere iz Poglavlja 9 dostupna su [uparena poređenja i izvorne mjere](osjetljivost/README.md#isti-upit-uz-promjenu-mjesta-agregacije-raspodjele-i-memorije).
Na dnevniku događaja mogu se uporediti ukupni bajtovi i bajtovi po redu.
Na upitu o troškovima otpreme (Tabela 18) mogu se zasebno pratiti učinci promjene
ključa raspodjele, mjesta agregacije i memorije radnih čvorova.

## Dva sintetička ogleda za H3

- **Poglavlje 8 i Tabela 19.** U [ogledima S0 do S5](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json)
  svaka od tri izvedbe ima pet izmijenjenih stanja i jedno polazno. Nakon
  [povezivanja planova po particijama](h3-odgovori/particije.csv) režim se
  održao u 14 od 15 poređenja. Jedina promjena operatora nastala je u S4
  pri nekolociranom spajanju. Rezultat se iz 90 mjerenih izvršenja ponavlja
  naredbom `python3 evaluacija/h3-odgovori/provjeri.py`.
- **Dopunski ogled u bilježnici 04.** [Raniji skup](podaci/h3_kontrolisani_panel.csv)
  ima po šest izmijenjenih stanja za svaku izvedbu, ukupno 105 izvršenja.
  U svih 18 poređenja podudaraju se operatori i mjesto redukcije.
  Prema [ranijem protokolu](../dokazi/05-h3-ponavljanje/h3-controlled-panel-v2/protocol.json)
  broj grupa ostaje isti kada raste broj događaja. U stanju S4 rastu oba broja.

## Dodatna analiza H3 po upitima

U [radnoj knjizi](h3-odgovori/H3-odgovori.xlsx) može se pratiti šta se
dogodilo s istim upitom pri promjeni obima, raspodjele ili WAN kašnjenja.
[Pitanja, odgovori i pravila poređenja](h3-odgovori/README.md) povezuju
378 mjerenih izvršenja iz O4 i O5 s izvornim SQL-om i oznakama tragova.
Za Tabelu 11 koriste se [84 poređenja iste izvedbe pri promjeni jednog uslova](h3-odgovori/po-upitu.csv).
Uz strogu provjeru režima [porede se i mjesto spajanja, mjesto agregacije i vrste prenosa](h3-odgovori/README.md#sličnost-po-mjestu-obrade-i-načinu-prenosa).
Za Tabelu 12 koriste se [rasponi u 40 parova izvedbi](h3-odgovori/stanja.csv)
iz 264 izvršenja.
Za primjer u kojem manje dohvata ne garantuje kraće čekanje na klijentu
izdvojiti logistički Q04 u stanjima L0 i L3.

Ista naredba za provjeru H3 ponavlja i ovu analizu iz [izvornih profila](../dokazi/12-makro-profil-i-prenos/). Potreban je Python 3.11 ili noviji.

## Sastav direktorija

- [`pokreni_evaluaciju.py`](pokreni_evaluaciju.py) izvršava sve četiri
  bilježnice redom u svježem prostoru imena, provjerava svih **126 brojeva iz
  rada** (`9 + 38 + 41 + 38`) i opcionalno upisuje osvježene izlaze nazad u
  `.ipynb` datoteke.
- [`podaci/`](podaci/) sadrži 15 malih CSV i JSON tabela (ukupno oko 0,8 MB),
  zapis porijekla [`PORIJEKLO.json`](podaci/PORIJEKLO.json) i kontrolne sume za
  svih 16 datoteka u [`SHA256SUMS`](podaci/SHA256SUMS). Bilježnice ne čitaju
  ništa izvan ovog direktorija.
- [`slike/`](slike/) sadrži tri konceptualna dijagrama izvezena u PNG obliku
  ([`h4-skriveni-rad.png`](slike/h4-skriveni-rad.png),
  [`princip-2x2.png`](slike/princip-2x2.png) i
  [`fcm-geometrija.png`](slike/fcm-geometrija.png)), koje bilježnice učitavaju
  i prikazuju bez ručnog crtanja šema u biblioteci `matplotlib`.

## Ponovno izvršavanje bez Jupytera

```sh
python3 evaluacija/pokreni_evaluaciju.py --provjeri  # izvrši i provjeri sve bez upisa
python3 evaluacija/pokreni_evaluaciju.py             # izvrši, provjeri i osvježi izlaze u .ipynb
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)    # provjera integriteta svih 16 ulaza
```

Ponovno pokretanje traje oko deset sekundi i zahtijeva Python 3.10 ili noviji
te biblioteke `pandas`, `numpy`, `matplotlib` i `Pillow`. Skripta radi iz bilo
kojeg radnog direktorija, provjerava manifest `podaci/SHA256SUMS` i očekivani
broj provjera po bilježnici, a u režimu `--provjeri` dodatno potvrđuje da
sačuvani `.ipynb` izlazi nisu zastarjeli. Svaka bilježnica može se otvoriti i
izvršavati ćeliju po ćeliju i u Jupyter okruženju.

## Šta se računa iz sirovih brojača, a šta se preuzima

- **Iz brojača po regionalnoj putanji (`podaci/putanje.csv`, 2.123 reda):**
  parametri standardizacije, veličine i učestalosti svih šest prototipova,
  direktno očitavanje razmjene i upisa na dva sloja (tri odgovora bez
  greške), cijena sažimanja na novoj logističkoj shemi, potpuna tabela
  prenosa kataloga na 11 testnih skupova i
  oba uslova prenosa te svi koraci primjera `LQ1` kroz H1, H2 i H3.
  U Tabeli 17 ocjenjuju se četiri odgovora na 201 mješovitoj putanji.
  Uz tri očitanja, prisustvo regionalne agregacije procjenjuje se pravilom
  `DRF > 5`. Greška tog postupka po SQL familijama iznosi `0,034`.
- **Iz sačuvanih udaljenosti i tabela po SQL familiji:** četiri nejednakosti
  potvrđujuće kampanje H1 (`97,9%` naspram `48,6%`), zaključani testovi za H1 i
  H2 (s vlastitim bootstrap postupkom u H2) i stabilnost ponavljanja (svih 162
  ponavljanja).
- **Kao gotove tabele:** upareni H4 snimci, naknadna `2×2` sinteza,
  kontrolisani H3 panel i `work_mem` krive. Centri prototipova ne uče se
  ponovo, već se učitavaju iz fiksiranog modela (`podaci/fiksirani_model.json`),
  tačno kao u radu.

## Putanja zajedničkog primjera `LQ1` kroz bilježnice

Upit `LQ1` (agregacija otpremljene mase po skladištu i danu nad novom
logističkom shemom) prati se redom kroz tri bilježnice i povezuje H1, H2 i H3
na istom SQL upitu:

| Korak | Bilježnica | Stanja upita `LQ1` | Šta demonstrira |
| --- | --- | --- | --- |
| **H1** | [`02_h1_profil_omjera.ipynb`](02_h1_profil_omjera.ipynb) | Šest EU stanja bez privremenog upisa (`partial` i `detail` pri obimu `1×`, `4×` i kašnjenju `40 ms`) | 8D profil omjera čuva razlike 100% na WAN mreži i 75% pri obimu `4×` (porast `DRF` s 3,68 na 12,14 usljed zasićenja broja grupa na 16.471) |
| **H2** | [`03_h2_prototipovi.ipynb`](03_h2_prototipovi.ipynb) | Četiri EU mješovita stanja (`L2c`, ravnomjerna i neravnomjerna raspodjela pri `64 MiB` i `64 KiB`) | Tvrdo K-means razvrstavanje spaja oba stanja s privremenim upisom u `C3` (grupa *Disk spill na oba sloja* u Tabeli 15), dok meka rekonstrukcija razdvaja stanja (`0,905`), ali podiže `MAE` i narušava monotonost (`1,527 > 1,223`) |
| **H3** | [`04_h3_prenos_i_granice.ipynb`](04_h3_prenos_i_granice.ipynb) | Istih šest EU stanja bez privremenog upisa iz H1 (`T_c = 0 B`) | Svih šest stanja dobija stabilnu oznaku `C2` (grupa *Snažna redukcija u regionu* u Tabeli 15), ali katalog lažno prijavljuje privremeni upis koordinatora (`0,972` tvrdo i `0,747` do `0,779` meko) |

Napomena o dvije logističke kampanje: arhivski skup `stara logistika` u datoteci
`putanje.csv` potiče iz [`../benchmarks/prenos-logistika-v1/README.md`](../benchmarks/prenos-logistika-v1/README.md)
s dva regiona (EU i US) i upitima od `Q01` do `Q12`, dok prospektivni skup
`nova logistika` (`L2`) s tri regiona (EU, US i APAC) i osam SQL familija
(od `LQ1` do `LQ6` uz varijante s neravnomjernošću) potiče iz direktorija
`benchmarks/reprezentacije-v1/`.

## Veza s poglavljima rada i paketom `dokazi/`

Sljedeća tabela povezuje četiri bilježnice sa završnom jedanaestopoglavnom
strukturom magistarskog rada (Poglavlja 7 do 10 i Prilozi A i B) te pripadajućim
izvorima u direktoriju `dokazi/`. Šire dopunske analize ostaju izvršive u ovim
bilježnicama i u paketu `dokazi/` radi potpune reproducibilnosti.

| Bilježnica | Poglavlja rada | Ulazne datoteke u `podaci/` | Izvor u paketu `dokazi/` |
| --- | --- | --- | --- |
| `01_h4_skriveni_rad.ipynb` | Poglavlje 7 (Odjeljak 7.3), Poglavlje 10 i Prilog B | `h4_parovi.csv` | [`../dokazi/02-h4-kompaktan-izlaz/`](../dokazi/02-h4-kompaktan-izlaz/), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `02_h1_profil_omjera.ipynb` | Odjeljak 9.2 (Slika 39) i Prilog A.4 (Tabela 22, AUROC) i dopunske provjere | `putanje.csv`, `fiksirani_model.json`, `h1_potvrdjujuca_udaljenosti.csv`, `h1_zakljucani_test.csv`, `h1_razvojni_poredak_parova.csv`, `h1_naknadna_sinteza.csv`, `iskljucene_celije.csv` (uz dokumentarni `manifest_blokova.csv`) | [`../dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/README.md), [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `03_h2_prototipovi.ipynb` | Poglavlje 9 i Poglavlje 10 | `putanje.csv`, `fiksirani_model.json`, `h2_zakljucani_test.csv`, `h2_sazimanje_mxn.csv`, `h2_mjesoviti_blokovi.csv`, `h2_ponavljanja_logistika.csv` | [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `04_h3_prenos_i_granice.ipynb` | Poglavlje 8, Odjeljak 9.5.3 (primjena grupa na drugoj shemi) i Poglavlje 10 | `putanje.csv`, `fiksirani_model.json`, `h3_kontrolisani_panel.csv`, `h3_work_mem_krive.csv` | [`../dokazi/05-h3-ponavljanje/`](../dokazi/05-h3-ponavljanje/), [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md), [`../dokazi/12-makro-profil-i-prenos/`](../dokazi/12-makro-profil-i-prenos/README.md) |

Zaključani paketi u direktoriju `dokazi/` ostaju izvor istine. Tačno porijeklo
i `SHA-256` kontrolna suma svake ulazne datoteke nalaze se u
[`podaci/PORIJEKLO.json`](podaci/PORIJEKLO.json), a verzionisane CSV datoteke u
`podaci/` dovoljne su za potpuno samostalno offline izvršavanje.

## Kolone u datoteci `podaci/putanje.csv`

Svaki red predstavlja jednu regionalnu putanju (jednu FDW granu) u jednom
stanju nakon uzimanja medijana preko ponavljanja:

| Kolona | Značenje |
| --- | --- |
| `state_path_id` | Jedinstvena oznaka reda, jednaka oznaci u inventaru paketa `dokazi/06-reprezentacije-v1/`. |
| `skup`, `uloga` | Skup kojem putanja pripada: skup za učenje, arhivski test ili prospektivni test. |
| `sql_familija`, `stanje`, `region` | SQL familija (jedinica zaključivanja), oznaka stanja i region. |
| `branch_ordinal` | Redni broj FDW grane unutar regiona. U 100 kombinacija stanja i regiona (unutar 48 stanja) region ima dvije grane, pa je puni ključ (`skup`, `sql_familija`, `stanje`, `region`, `branch_ordinal`). |
| `W`, `R_g` | Redovi koje osnovni skenovi na workerima emituju nakon lokalnih filtera (ne svi skenirani redovi) i redovi koje region vraća prema GAC-u. |
| `T_w`, `T_w_max`, `T_c` | Obim *disk spill* upisa svih radnih čvorova, najopterećenijeg radnog čvora i koordinatora. Kolone čuvaju bajtove, dok se u Poglavlju 5 broje blokovi od 8 KiB. Za ograničenja obuhvata `T_c` vidi Odjeljak 10.3 i Prilog A.8. |
| `W_visak`, `W_visak_max`, `ISF_W` | Višak najopterećenijeg workera, njegov maksimum i njihov omjer (neravnomjernost od 0 do 1). |
| `C`, `K_f`, `S_f`, `KfSf`, `R_f` | Broj pregleda redova na `Foreign Scan`, broj dohvata, kapacitet jedne serije, ukupni kapacitet svih serija i broj lokalno odbačenih redova. |
| `C / KfSf` (`fdw_visit_cap`) | Omjer broja pregleda i kapaciteta dohvata pokazuje popunjenost serija kada GAC svaki primljeni red pregleda jednom. Pri ranom prekidu dio redova može ostati nepregledan, a pri ponovnom čitanju iz bafera omjer može premašiti jedinicu. |
| `D_rep`, `B`, `E` | Bajtovi datoteka `repartition` razmjene, primljeni TCP bajtovi i redovi koje `Foreign Scan` propusti dalje ($E_{\mathrm{fdw}}$). |
| `gac_ms`, `fdw_ms`, `reg_ms` | Trajanja na GAC-u, na FDW granici i unutar regiona. |
| `regionalna_agregacija`, `repartition`, `upis_workera`, `upis_koordinatora` | Četiri referentne oznake. Agregacija se provjerava u planu. U razvojnom skupu ostale tri oznake mogu se očitati i iz pozitivnih vrijednosti `D_rep`, `T_w` i `T_c`, tim redom. |

## Napomene o tačnosti i arhiviranim kontrolama u bilježnicama

- **H1 razvojni presjek:** oba ulaza za poredak parova koriste istih 1.180
  putanja i istih 15 ocijenjenih familija. Četiri medijanska pomaka pri
  kontrolisanoj promjeni obima iznose 1,49, 3,70, 1,41 i 0,19.
- **H2 bootstrap intervali:** u bilježnici `03_h2_prototipovi.ipynb` intervali
  se računaju istim fiksiranim parametrima kao u protokolu rada (2.000
  ponavljanja i sjeme 2026), pa se u potpunosti podudaraju s Poglavljem 9.
- **Arhivirane dopunske kontrole u bilježnicama (svih 162 ponavljanja, puni
  pregled 11 skupova, rani panel od 18 poređenja, `LQ1` i `work_mem` krive):**
  ove provjere ostaju izvršive u bilježnicama `02`–`04` te u paketu `dokazi/`
  radi potpune transparentnosti, dok završni tekst rada H3 vrednuje kroz
  faktorske panele makro-profila (`O4`, `O5` i `O6`, Poglavlje 8), a neuspjeh
  prenosa naučenih centara iz `O7` u `O8` sažima na kraju Poglavlja 9.
- **H4 nedostupna mjerenja:** međurezultati `repartition` razmjene i udio
  podplana postoje samo na pet nekolociranih strana (10 od 72 snimka). Ostale
  strane ostaju prazne (`NaN`) uz status `nije primjenjivo`, budući da prazno
  polje ne znači nula.
- **Naknadna `2×2` sinteza:** ne predstavlja potvrđujući test, jer su blokovi
  složeni nakon mjerenja i više njih sadrži samo po jednu SQL familiju.

## Šta nije uključeno u ovaj direktorij

- Sirovi paketi tragova (oko 13,9 GiB u zasebnoj eksternoj arhivi) i ekstrakcija
  brojača, čiji se identiteti i kontrolne sume nalaze u paketima `dokazi/` i
  `provenance/`.
- Ponovno učenje centara klastera i unakrsna provjera, budući da bilježnice
  koriste fiksirani model.
- Tehnička validacija sistema Citracer iz Poglavlja 6, koja se nalazi u
  direktoriju [`../dokazi/01-tehnicka-validacija/`](../dokazi/01-tehnicka-validacija/).
