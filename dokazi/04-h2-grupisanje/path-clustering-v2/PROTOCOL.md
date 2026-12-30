# Zamrzavanje regionalnog opisa i poređenje grupisanja

Ovaj protokol je zapisan prije pokretanja novog grupisanja. Izbor formula
koristi već poznate rezultate razvoja; nije nezavisna potvrda H1.
Nema novih SQL izvršenja niti izmjena prethodnih dokaznih paketa.

## 1. Ulaz i FDW korekcija

Jedna putanja ima vlastitu FDW granu/poziv, povezanu regionalnu naredbu i
pripisani worker rad. Region nije ključ. Koristi se glavni korpus, ne H1/H3
paneli. Dvije potpune replike daju jedan red: medijan po koordinati.

Predložene kolone, ovim redom:

1. `worker_base_scan_emissions_per_regional_root_emission`: W/Rg.
2. `fdw_visit_capacity`: C/(K*S), C=E+Rf.
3. `fdw_local_rejection`: Rf/C.
4. `worker_input_isf_max`: postojeća normalizovana neravnomjernost.
5. `worker_temp_per_input_row`: Tw/W.
6. `regional_temp_per_output_row`: Tr/Rg.

W su osnovne worker emisije, Rg emisije regionalnog korijena, E emisije
tačnog Foreign Scan operatora, Rf njegovo lokalno odbacivanje, K broj
opaženih FETCH poziva, S njihov konfigurirani fetch_size. Tw i Tr su temp
upisi na već definisanim, odvojenim opsezima. To nisu CPU pritisak, RAM
iskorištenost, mrežni kapacitet ni broj jedinstvenih redova.

Rf=0 smije se izvesti samo ako provjereni potpuni svojstveni zapis stvarnog
Foreign Scan operatora nema `Filter` ni kontradiktoran brojač. Ako Filter
postoji, potreban je eksplicitan nenegativan brojač. Rows i odbačeni redovi
množe se petljama; temp i bajtovi ne. Izvorni trag se provjerava kontrolnom
sumom, a svojstva prema tačnom operatoru. Nedostupno i nulti nazivnik nisu
nula. C/(K*S) su posjete po konfigurisanom kapacitetu, ne izmjerena popunjenost
paketa; E+Rf može imati zaokruživanje i ponovljenu potrošnju.

Osnova pravila: PostgreSQL `explain.c`, `T_ForeignScan` i
`show_instrumentation_count`; Citracer `reconstruction/plans.py::add_plan`
čuva sva svojstva osim izdvojenih podplanova.
[PostgreSQL izvor](https://github.com/postgres/postgres/blob/REL_17_STABLE/src/backend/commands/explain.c).

## 2. Provjera i zaključavanje

Prikazati dostupnost prije isključenja, razloge, obuhvat po porodici,
simetričnu razliku replika 2|a-b|/(|a|+|b|) (dvije nule daju nulu), posebno
aktivne parove, raspon i Spearman korelacije. Korelacija nije algebarska
jednakost: ne uklanjati fizički različite koordinate samo zbog korelacije.
Ne birati kolone prema silhouetteu. Ako kolona postane konstanta ili nema
dovoljne zajedničke populacije, zaustaviti postupak i dokumentovati nalaz.

Potrebne su dvije jedinstvene replike, dokazano povezivanje, potpun opis
zabilježenog worker rada i sve konačne vrijednosti. Nema imputacije.
Matrica, metapodaci, definicije, izvorne vrijednosti, planovi i protokol
dobijaju manifest prije fitovanja. Stari freeze-v1 ostaje netaknut.

## 3. Isti uslovi za FCM i K-means

Sve koordinate: log(1+x), zatim standardizacija populacijskom standardnom
devijacijom. Parametri se računaju samo na referentnim redovima; nulta
devijacija u foldu daje skalu 1. Jednaka težina po stanje-putanji, ne po
snimku. Stanja s više putanja imaju veći uticaj na fit; taj izbor se ne
predstavlja kao jednako ponderisanje globalnih izvršenja.

K=2,3,4,5,6; sjeme 0..9. FCM m=2, najviše 1000 iteracija, tolerancija
promjene ciljne funkcije 1e-7; koristi se postojeći fit_fcm iz
master_regimes.representation_audit. K-means: k-means++, Lloyd, n_init=1
po sjemenu, max_iter=1000, tol=1e-7. Najmanja ciljna funkcija po algoritmu
i K bira inicijalizaciju, ne fizičke oznake.

K prihvatljiv za opisne kartice: oba odabrana fita konvergiraju, svaki
dominantni klaster ima barem 5% referentnih putanja i 10 različitih stanja.
Zajednički geometrijski rezultat je prosjek dva silhouettea. Bira se
najmanji prihvatljivi K unutar 0,02 najboljeg rezultata. Ako nema takvog K,
nema preporučenog modela; sačuvati rezultate mreže bez izmišljanja režima.
Silhouette koristi dominantne oznake, nije test koristi članstva.

Na punom korpusu prikazati sve K, ARI među sjemenima, originalne jedinice
centara, raspone članova i stvarne reprezentativne planove. Centar nakon
inverzne transformacije nije aritmetički prosjek izvornih veličina.
Projekcija dvije replike provjerava osjetljivost na opaženu razliku snimaka,
ne dugoročnu stabilnost ili generalizaciju.

## 4. Unaprijed definisana ograničena H2 provjera

Pitanje: može li sažetak putanje sačuvati četiri odvojene opažene pojave:
worker spill, regionalni spill, join u pripisanim worker planovima i
agregacija u povezanim regionalnim planovima? Oznake potiču iz operatora,
ne iz imena scenarija. Odsustvo važi za pregledane pripisane planove,
ne za rad koji nikada nije snimljen. Neslaganje replika daje nepoznatu
oznaku. Te oznake nisu nove koordinate i nisu nezavisno mjerenje van traga.
Spill oznake su fizički povezane s temp koordinatama; ovo je provjera
očuvanja dokaza u sažetku, ne otkrivanje nepoznatog uzroka.

Izostaviti cijelo logical_question_id. Sva stanja, putanje i replike tog
pitanja ostaju izvan fitovanja, skaliranja, izbora K i tumačenja profila.
K se bira istim pravilom samo na treningu, bez testnih oznaka. Neuspjeli
fold se prijavljuje, ne zamjenjuje povoljnijom podjelom.

Za svaki profil iz treninga izračunati udio opažene pojave među njegovim
dominantnim članovima, s ukupnom težinom 1 po stanju. Ista FCM tabela udjela
služi za dva izlaza: (a) udio dominantnog profila; (b) suma tih istih udjela
ponderisana punim članstvima. Tako se mijenja samo izlaz, ne centri ni
značenje profila. K-means koristi udio svog tvrdog profila. Nedostajuće
oznake se ne popunjavaju; ako profil nema oznaku, koristi se trening-udio
i takav slučaj se evidentira. Referenca bez grupisanja je trening-udio.

Izlazi su opisni skorovi, ne kalibrisane vjerovatnoće uzroka. Ocjena je
srednja kvadratna greška skora prema 0/1 opažanju (Brier oblik), prvo po
stanju pa po pitanju. Prikazati svaku pojavu i svaki fold, plus podskup
s najmanje dvije pozitivne oznake među četiri poznate. Nema p-vrijednosti
ni tvrdnje o nezavisnosti putanja. Niži rezultat je bolji. Prednost članstva
za ovaj zadatak zahtijeva niži makro-prosjek od oba tvrda izlaza i reference
bez grupisanja, ukupno i u podskupu koegzistencije. Inače je nalaz mješovit
ili prednost nije demonstrirana. Ovo nije potpuna provjera široke H2.

Postojeći H1/H3 paneli nisu tajni testni skup: bili su dostupni pri razvoju.
Ovaj korak ih ne refituje niti ih proglašava testom generalizacije novog
modela. Zamrznuti centri omogućavaju zasebnu kasniju H3 projekciju.

## Završetak

Četiri isporuke: FDW dokazne ćelije; pregled šest koordinata; zaključani
ulaz/protokol; modeli, poređenja i kratke kartice. Nema nove pretrage formula,
novih SQL upita, PCA, NMF, pritisnih rangova ni izmjene rukopisa.
