# Evaluacija rezultata rada po hipotezama (H4, H1, H2 i H3)

Ovaj direktorij pruža najkraći put do provjere eksperimentalnog dijela
magistarskog rada (Poglavlja 7 do 10). Umjesto jednog dugačkog izvještaja,
svaka hipoteza ima sopstvenu izvršenu bilježnicu koja najprije uvodi ideju na
konkretnom primjeru, a zatim prolazi kroz čitav skup podataka i automatski
provjerava brojeve iz rada. Bilježnica za H1 uključuje ispravljeni izbor parova
po protokolima svih 500 stanja, dok su kompletni rezultati za 15 ocijenjenih
familija, oba postupka standardizacije, odvojene kontrole i upareni benchmark
režijskog troška zabilježeni u dokumentu
[revizija eksperimenata](../dokazi/08-revizija/README.md). Za direktan pregled
punih SQL tekstova svih upita dostupan je katalog
[`../benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md).

## Pregled četiri hipoteze

Analitički SQL upit u ovom okruženju prolazi kroz globalni analitički čvor
(**GAC**), regionalne Citus koordinatore i workere, pa nijedan čvor sam ne vidi
cijelo izvršenje. Alat Citracer spaja tragove sa svih slojeva u jedinstvenu
sliku, a četiri bilježnice provjeravaju četiri redom povezana pitanja:

| Bilježnica | Hipoteza i istraživačko pitanje | Ishod | Glavni nalaz |
| --- | --- | --- | --- |
| [`01_h4_skriveni_rad.ipynb`](01_h4_skriveni_rad.ipynb) | **H4:** Šta ostaje skriveno iza malog izlaza prema GAC-u? | potvrđena | Izlaz od 0,7 do 65,0 kB (najviše 64 KiB, odnosno 13,1 do 65,0 kB za parove spajanja) skriva 31,5 do 100,2 MB u regionu i promjenu balansa u 12 od 13 parova |
| [`02_h1_profil_omjera.ipynb`](02_h1_profil_omjera.ipynb) | **H1:** Čuvaju li omjeri sliku izvršenja pri rastu obima i kašnjenja? | djelimično potvrđena | Tačnost 97,9% prema 48,6% pri četverostrukom rastu obima, uz neodlučen zaključani test prema log-apsolutnim brojačima |
| [`03_h2_prototipovi.ipynb`](03_h2_prototipovi.ipynb) | **H2:** Pomaže li sažimanje u šest prototipova i neizrazito (FCM) grupisanje? | nije potvrđena | Razlika FCM minus K-means iznosi `+0,014` uz interval povjerenja koji prelazi nulu, dok direktno čitanje traga daje MSE `0,000` (8D pravilo `0,034` po familijama i `0,058` po putanjama) |
| [`04_h3_prenos_i_granice.ipynb`](04_h3_prenos_i_granice.ipynb) | **H3:** Ponavljaju li se obrasci kroz obim, raspodjelu i WAN kašnjenje? | podijeljena | Fizička struktura ponavlja se u svih 18 poređenja, a omjeri toka u 12 od 18 poređenja (uz arhivirane provjere prenosa i `work_mem` krive) |

Sve četiri bilježnice sačuvane su sa stvarnim izlazima (tabele i 16 ugrađenih
PNG grafikona i dijagrama), pa su odmah čitljive bez ponovnog pokretanja. Pored
završnih rezultata iz rada, svaka bilježnica sadrži i kratke prikaze naivnih
ili neuspjelih pokušaja (kolizija globalnog vektora, slučaj `IQR = 0`,
fizički isključene ćelije i geometrijska zamka raspodijeljenih stepena
pripadnosti) koji jasno ilustruju zašto konačni postupak ima upravo takve
granice.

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
  direktno očitavanje osobina (`0` grešaka), cijena sažimanja na novoj
  logističkoj shemi, potpuna tabela prenosa kataloga na 11 testnih skupova i
  oba uslova prenosa te svi koraci primjera `LQ1` kroz H1, H2 i H3.
- **Iz sačuvanih udaljenosti i tabela po SQL familiji:** četiri nejednakosti
  potvrđujuće kampanje H1 (`97,9%` naspram `48,6%`), zaključani testovi za H1 i
  H2 (s vlastitim bootstrap postupkom u H2) i stabilnost ponavljanja (svih 162
  ponavljanja).
- **Kao gotove tabele:** upareni H4 snimci, naknadna `2×2` sinteza,
  kontrolisani H3 panel i `work_mem` krive. Centri prototipova ne uče se
  ponovo, nego se učitavaju iz fiksiranog modela (`podaci/fiksirani_model.json`),
  tačno kao u radu.

## Putanja zajedničkog primjera `LQ1` kroz bilježnice

Upit `LQ1` (agregacija otpremljene mase po skladištu i danu nad novom
logističkom shemom) prati se redom kroz tri bilježnice i povezuje H1, H2 i H3
na istom SQL upitu:

| Korak | Bilježnica | Stanja upita `LQ1` | Šta demonstrira |
| --- | --- | --- | --- |
| **H1** | [`02_h1_profil_omjera.ipynb`](02_h1_profil_omjera.ipynb) | Šest EU stanja bez privremenog upisa (`partial` i `detail` pri obimu `1×`, `4×` i kašnjenju `40 ms`) | 8D profil omjera čuva razlike 100% na WAN mreži i 75% pri obimu `4×` (pad `DRF` usljed zasićenja broja grupa na 16.471) |
| **H2** | [`03_h2_prototipovi.ipynb`](03_h2_prototipovi.ipynb) | Četiri EU mješovita stanja (`L2c`, ravnomjerna i neravnomjerna raspodjela pri `64 MiB` i `64 KiB`) | Tvrdo K-means razvrstavanje spaja oba stanja s privremenim upisom u `C3` (**P4** u radu), dok meka rekonstrukcija razdvaja stanja (`0,905`), ali podiže `MAE` i narušava monotonost (`1,527 > 1,223`) |
| **H3** | [`04_h3_prenos_i_granice.ipynb`](04_h3_prenos_i_granice.ipynb) | Istih šest EU stanja bez privremenog upisa iz H1 (`T_c = 0 B`) | Svih šest stanja dobija stabilnu oznaku `C2` (**P1** u radu), ali katalog lažno prijavljuje privremeni upis koordinatora (`0,972` tvrdo i `0,747` do `0,779` meko) |

Napomena o dvije logističke kampanje: arhivski skup `stara logistika` u datoteci
`putanje.csv` potiče iz [`../benchmarks/prenos-logistika-v1/README.md`](../benchmarks/prenos-logistika-v1/README.md)
s dva regiona (EU i US) i upitima od `Q01` do `Q12`, dok prospektivni skup
`nova logistika` (`L2`) s tri regiona (EU, US i APAC) i osam SQL familija
(od `LQ1` do `LQ6` uz varijante s neravnomjernošću) potiče iz direktorija
`benchmarks/reprezentacije-v1/`.

## Veza s poglavljima rada i paketom `dokazi/`

Sljedeća tabela povezuje četiri bilježnice sa završnom jedanaestopoglavnom
strukturom magistarskog rada (Poglavlja 7 do 10 i Prilog B) te pripadajućim
izvorima u direktoriju `dokazi/`. Šire dopunske analize ostaju izvršive u ovim
bilježnicama i u paketu `dokazi/` radi potpune reproducibilnosti.

| Bilježnica | Poglavlja rada | Ulazne datoteke u `podaci/` | Izvor u paketu `dokazi/` |
| --- | --- | --- | --- |
| `01_h4_skriveni_rad.ipynb` | Poglavlje 7 (Odjeljak 7.3), Poglavlje 10 i Prilog B | `h4_parovi.csv` | [`../dokazi/02-h4-kompaktan-izlaz/`](../dokazi/02-h4-kompaktan-izlaz/), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `02_h1_profil_omjera.ipynb` | Poglavlje 7 i Poglavlje 10 | `putanje.csv`, `fiksirani_model.json`, `h1_potvrdjujuca_udaljenosti.csv`, `h1_zakljucani_test.csv`, `h1_razvojni_poredak_parova.csv`, `h1_naknadna_sinteza.csv`, `iskljucene_celije.csv` (uz dokumentarni `manifest_blokova.csv`) | [`../dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/README.md), [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `03_h2_prototipovi.ipynb` | Poglavlje 9 i Poglavlje 10 | `putanje.csv`, `fiksirani_model.json`, `h2_zakljucani_test.csv`, `h2_sazimanje_mxn.csv`, `h2_mjesoviti_blokovi.csv`, `h2_ponavljanja_logistika.csv` | [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| `04_h3_prenos_i_granice.ipynb` | Poglavlje 8 i Poglavlje 10 | `putanje.csv`, `fiksirani_model.json`, `h3_kontrolisani_panel.csv`, `h3_work_mem_krive.csv` | [`../dokazi/05-h3-ponavljanje/`](../dokazi/05-h3-ponavljanje/), [`../dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`../dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |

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
| `T_w`, `T_w_max`, `T_c` | Privremeni upis na disk u bajtovima: workeri ukupno, najopterećeniji worker i regionalni koordinator. |
| `W_visak`, `W_visak_max`, `ISF_W` | Višak najopterećenijeg workera, njegov maksimum i njihov omjer (neravnomjernost od 0 do 1). |
| `C`, `K_f`, `S_f`, `KfSf`, `R_f` | FDW dohvat: obrađeni redovi, broj dohvata, veličina dohvata, njihov proizvod i redovi koje GAC naknadno odbaci. |
| `D_rep`, `B`, `E` | Međurezultati `repartition` razmjene u bajtovima, FDW bajtovi i redovi koje GAC zadrži. |
| `gac_ms`, `fdw_ms`, `reg_ms` | Trajanja na GAC-u, na FDW granici i unutar regiona. |
| `regionalna_agregacija`, `repartition`, `upis_workera`, `upis_koordinatora` | Četiri binarne osobine plana, uvijek ovim redoslijedom. |

## Napomene o tačnosti i arhiviranim kontrolama u bilježnicama

- **H1 razvojni presjek:** oba ulaza za poredak parova koriste istih 1.180
  putanja i istih 15 ocijenjenih familija. Četiri medijanska pomaka pri
  kontrolisanoj promjeni obima iznose 1,49, 3,70, 1,41 i 0,19.
- **H2 bootstrap intervali:** u bilježnici `03_h2_prototipovi.ipynb` intervali
  se računaju istim fiksiranim parametrima kao u protokolu rada (2.000
  ponavljanja i sjeme 2026), pa se u potpunosti podudaraju s Poglavljem 9.
- **Arhivirane dopunske kontrole u bilježnicama (svih 162 ponavljanja, puni
  pregled 11 skupova i `work_mem` krive):** ove provjere ostaju izvršive u
  bilježnicama `03` i `04` te u paketu `dokazi/` radi potpune transparentnosti,
  dok su u završnom tekstu rada objedinjeni kontrolisani H3 panel (svih 18
  poređenja za fizičku strukturu i 12 od 18 za omjere toka), sažetak prenosa po
  grupama i analiza primjera `LQ1` u Poglavljima 8 i 9.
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
