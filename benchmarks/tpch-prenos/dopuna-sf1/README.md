# Ponovno izvršavanje izostavljenih TPC-H upita na SF=1

Dopuna od 1. decembra 2026. odgovara na dva pitanja. Može li se nakon popravke Citracera izvorni SQL završiti s upotrebljivim tragom, te može li se u slučajevima dugog ponavljanja istog regionalnog čitanja isti poslovni rezultat dobiti skupovnim grupisanjem koje izbjegava tu obradu? Rezultati su prikupljeni na istoj DBGEN populaciji od 8.661.245 redova, uz iste QGEN parametre i tri logička regiona bez dodatnog WAN kašnjenja, s prethodno provjerenom verzijom ekstenzije na svih deset čvorova. Prateći dokumenti su [prvobitni eksperiment](../README.md), [raspored i rokovi](schedule.json) te [otisci ulaza](LOCK.json).

Izvršena su 23 pokušaja, 15 s izvornim SQL-om i osam s četiri unaprijed zapisana skupovna oblika. Za svako završeno izvršenje broj redova i SHA-256 multiskupa upoređeni su s referentnim odgovorom izvornog QGEN upita na zasebnoj PostgreSQL instanci, a potpunost traga provjerena je odvojeno. Dobijen je 21 tačan odgovor i 18 potpunih tragova. Pregled PostgreSQL dnevnika za period kampanje na svih deset čvorova dao je nula zapisa o prekidu procesa signalom, ponovnoj inicijalizaciji ili grešci `PANIC`. Provjera poslije uklanjanja eksperimentalnih shema i mjerača potvrdila je obnovu konfiguracije i dostupnost sva četiri SQL cilja. Detaljni zapisi nalaze se u [pojedinačnim izvršenjima i otiscima](izvrsenja.csv), [pregledu dnevnika](provjera-procesa.json) i [završnom zapisu obnove](obnova.json).

| Upit | Izvorni SQL na SF=1 | Skupovni SQL na SF=1 | Šta se promijenilo |
| --- | --- | --- | --- |
| Q2 | 10,14 i 9,94 s. Oba odgovora imaju 100 redova, oba traga su nepotpuna. | 3,44 i 3,44 s. Oba traga potpuna. | Minimum cijene za dio računa se prozorskom funkcijom. Zadržavaju se i dobavljači s istom najnižom cijenom. [SQL](q2.sql) |
| Q16 | 2,54 i 2,07 s. Oba odgovora imaju 18.315 redova, oba traga su potpuna. | | Dobijeno je šest upotrebljivih parova. U tri dodatna para nedostaje mjera FDW redova potrebna za profil. |
| Q17 | 212,49 s. Tačan odgovor od jednog reda, nepotpun regionalni trag. | 40,56 i 39,45 s. Oba traga potpuna. | Prosječna količina izračunava se jednom za svaki dio. Na izvornom SQL-u svaki od šest workera primio je 4.096 događaja i odbacio još 80.944 zbog granice prozora. [SQL](q17.sql), [prozori po čvoru](prozori.csv) |
| Q20 | Prekid na 1.800 s. Konačni odgovor nepoznat. | 6,97 i 6,67 s. Oba odgovora imaju 179 redova i oba traga su potpuna. | Godišnje količine prvo se zbroje po dijelu i dobavljaču, a potom uporede sa zalihom. [SQL](q20.sql) |
| Q21 | Prekid na 1.800 s. Konačni odgovor nepoznat. | 3,73 i 3,89 s. Oba odgovora imaju 100 redova i oba traga su potpuna. | Grupisanje po narudžbi izdvaja jedinog dobavljača koji je kasnio i čuva broj njegovih zakašnjelih stavki. [SQL](q21.sql) |

Upareni medijani ili rasponi iz većih performansnih studija ovdje se ne procjenjuju. U tabeli su navedena pojedinačna trajanja SQL-a, a kontrole potvrđuju tačan odgovor za ovu populaciju i parametre. Svaki novi SQL oblik mijenja plan i zato ima zaseban par ponavljanja. Prekidi nakon 30 minuta daju donju granicu vremena do potpunog odgovora za posmatrano izvršenje.

## Zašto je deset putanja i dalje izostavljeno

Svih osam novih izvršenja izvornog Q5, Q7, Q8 i Q11 dalo je tačan odgovor i potpun trag. Po regionu i identitetu grane pronađene su iste prethodno izostavljene putanje. Kod Q5, Q7 i Q8 po dva para imaju nulti nazivnik, a kod Q11 četiri, pa je u sva četiri upita prihvaćeno redom 16, 16, 22 i 14 parova. Nula izmjerenih redova na grani može se navesti kao fizičko opažanje, dok omjer koji zahtijeva dijeljenje nulom ostaje nedefinisan. Podaci se nalaze u [brojačima po putanji](putanje.csv), [razlozima po paru](parovi.csv) i [prethodnim parovima](../../../dokazi/09-tpch-prenos/pairs.csv).

## Šta dopuna govori o radu

**Prenos modela.** Šest parova izvornog Q16 proširuje naknadnu provjeru sa 17 upita i 170 parova na 18 upita i 176 parova. Prvobitnih 16 upita, već dodani Q3 i novi Q16 nose jednaku težinu po upitu. Na istih pet fiksiranih parova modela prosječni MSE iznosi 0,01820 za prirodni uzorak i 0,02507 za balansirani. Razlika je +0,00688, s intervalom od +0,00260 do +0,01081 pri 2.000 uparenih bootstrap izvlačenja upita. Smjer je isti kao u primarnom panelu, a rezultat predstavlja dopunsku analizu na popravljenoj verziji instrumenta. Prateće tabele su [greške po upitu i modelu](mse.csv) i [prvobitna procjena s dodatkom Q3](../../../dokazi/10-tpch-mreza/dopunski-prenos.csv).

**Razmjena podataka.** Do prekida Q21 zabilježeno je 25,51 do 25,54 GB između workera i regionalnih koordinatora te oko 15,68 GB između regionalnih koordinatora i GAC-a. U prvom potpunom skupovnom izvršenju Q21 isti slojevi prenijeli su 12,3 do 19,5 MB i 15,6 do 20,1 MB. Q20 je do prekida na prvom sloju prenio oko 3,65 GB, a na drugom 125,8 do 126,5 MB. Raspon je posljedica očitanja IPv4 brojača jednom u sekundi. Svaki sloj sabira oba smjera i svaki paket broji kod pošiljaoca. SQL vrijeme i mrežne brojke potiču iz istog pokušaja, pri čemu mrežni promet izvan pojedinog operatora može ući u posmatrani prozor. Detaljni podaci čuvaju se u [obimu po sloju i pokušaju](ishodi-i-mreza.csv) i [zasebnim GAC TCP očitanjima](tcp-gac.csv).

## Reprodukcija

Iz korijena repozitorija pokreće se skripta za provjeru koja ispituje kontrolne sume, povezuje SQL s prvobitnim rasporedom i odgovorima, ponovo uparuje putanje, primjenjuje fiksirane modele i računa dopunski interval:

```sh
python3 benchmarks/tpch-prenos/dopuna-sf1/provjeri.py
```

Za lokalno ponavljanje mrežnog obračuna i provjeru sirovih arhiva (koje ostaju izvan kompaktnog javnog paketa) priloženi su [otisci ulaznih mrežnih datoteka](mrezni-ulazi.json).
