# H3 · Šta se ponavlja kada se promijene uslovi izvršavanja?

## Promjena režima jedne izvedbe (Tabela 11)

U [po-upitu.csv](po-upitu.csv) svaki red poredi istu izvedbu u dva stanja
koja se razlikuju po jednom uslovu. [Provjera](provjeri.py) grupiše 84 reda
po koloni `faktor`. Ako se promijene operatori, poređenje ulazi u posljednju
kolonu čak i ako se istovremeno promijene slojevi s upisima.
Uz iste operatore provjerava se na kojim su slojevima iznosi
`T_gac`, `T_c` i `T_w` pozitivni. Vrste prenosa ostaju iste u svih 84 poređenja.

| Promjena | Isti režim | Samo slojevi s upisima | Operatori |
| --- | ---: | ---: | ---: |
| WAN kašnjenje | 14 | 0 | 0 |
| Obim | 25 | 9 | 1 |
| Udio EU | 25 | 8 | 2 |

Svih 20 promjena potiče s logističke sheme. U 19 slučajeva barem je jedan
sloj počeo upisivati privremene blokove, a u dva od njih promijenili su se
i operatori. U zasebnoj primarnoj provjeri na sintetičkoj shemi porede se
sva stanja s polaznim, uključujući i dvije [kombinacije uslova](kombinacije.csv).

U poređenju L2 i L4 obim je dvostruk, a udio EU raste s 50% na 90%.
Za Q04, Q05 i Q06 u obje izvedbe i sva tri ponavljanja ukupan broj
baznih redova ostaje isti. Upisi radnih čvorova pojavljuju se samo u EU.
Za Q09 s prenosom detalja nestaju upisi radnih čvorova, dok koordinator
počinje upisivati privremene blokove. Funkcija `check_redistribution`
provjerava ove primjere nakon dopune zbira koordinatora.

### Sličnost po mjestu obrade i načinu prenosa

U 114 epizoda (18 u S, 86 u L i 10 u W) snimljeno je 378 izvršenja.
U svakoj epizodi režim je isti u sva tri ili svih pet ponavljanja.

U naknadnoj provjeri funkcija `placement` izdvaja slojeve s agregacijom
(`Aggregate`), slojeve sa spajanjem (`Hash Join`, `Merge Join` ili
`Nested Loop`) i vrste prenosa (FDW, *repartition*, *broadcast*).
Slojevi su GAC, regionalni koordinator i radni čvorovi. Izostanak
operacije daje prazan skup slojeva. Za sličnost po mjestu obrade i načinu
prenosa traži se podudaranje sva tri skupa. Algoritam spajanja i slojevi
na kojima su upisani privremeni blokovi mogu se razlikovati.

Po tom kriteriju sličnost postoji u svih 15 sintetičkih poređenja i u
svakom od 84 poređenja po jednom uslovu. Devet poređenja ulazi u oba
pregleda. Brojevi se zato ne sabiraju. U 40 parova iz Tabele 12
izvedbe daju isti rezultat, a u planovima se razlikuju po prisustvu
agregacije na regionalnom koordinatoru. U tim parovima mjesto agregacije
određuje SQL izvedba. Provjera pokazuje vidi li se ta razlika u planovima.
Izvorni kriterij K1 ostaje nepromijenjen.

## Poređenje dvije izvedbe u istom stanju (Tabela 12)

Za Tabelu 12 u radu čita se [stanja.csv](stanja.csv).
Svaki od 40 redova povezuje isti upit i iste uslove s dvije izvedbe.
Svako od 264 izvršenja upotrijebljeno je po jednom. Izvedbe unutar para
vraćaju isti rezultat. Regionalna agregacija u svih 40 parova smanjuje
i broj dohvata i FDW čekanje. U 33 para klijent čeka kraće,
u šest se rasponi preklapaju, a u jednom čeka duže.

Redovima Tabele 12 redom odgovaraju kolone `Kf`, `t_ost` i `client_ms`.
Za svaku mjeru upoređuju se rasponi uz regionalnu agregaciju (P) i prenos
detalja (D). Ako je `P_max < D_min`, mjera je manja uz agregaciju. Ako je
`P_min > D_max`, mjera je veća. U ostalim parovima rasponi se preklapaju.
Oznake `seq_D` i `seq_P` vode do [izvršenja](tragovi.csv) unutar istog panela.

Za provjeru opstaje li prednost pri promjeni uslova prate se obje izvedbe.
Tu se povezuju dva reda iz prethodne tabele. Isti polazni red može poslužiti
za više promjena. Tako nastaje 30 jednofaktorskih poređenja iz 244
različita izvršenja u [odgovori.csv](odgovori.csv).

[Otvoriti radnu knjigu](H3-odgovori.xlsx) i na listu **Vodič** izabrati tabelu. Za početak je dovoljno u listu **Parovi** izdvojiti upit **Q04** i poređenje **L0 → L3**.

Jedan upit o reklamacijama može se dobiti na dva načina. Regioni mogu preko FDW veze poslati svaki red globalnom analitičkom čvoru (GAC) ili prvo sabrati iznose po sedmici i poslati agregirane redove. Obje izvedbe daju isti rezultat u istom stanju. Šta ostaje od prednosti regionalne agregacije kada se broj pošiljki učetverostruči?

| Izmjereno na Q04 | 125.000 pošiljki (L0) | 500.000 pošiljki (L3) |
| --- | ---: | ---: |
| FDW dohvati (`Kf`), detalji → agregirani redovi | 26 → 2 | 98 → 2 |
| FDW čekanje (`t_ost`), detalji → agregirani redovi | 32,4 → 11,9 ms | 102,7 → 11,5 ms |
| Medijan čekanja na klijentu, detalji → agregirani redovi | 302 → 341 ms | 637 → 487 ms |
| Blokovi koje su radni čvorovi prijavili za *disk spill* uz agregirane redove | 0 | 1.338 |

**Regionalna agregacija smanjuje broj dohvata i FDW čekanje (`t_ost`) pri oba obima.** Pri većem obimu pojavljuje se i *disk spill* na radnim čvorovima. Klijent kraće čeka uz regionalnu agregaciju samo pri većem obimu. Ovaj primjer razdvaja tri pitanja o istim mjerenjima.

## Gdje se nalazi odgovor

| Pitanje | List i izvorni podaci | Jedan red predstavlja |
| --- | --- | --- |
| Ponavlja li se prednost regionalne agregacije pri promjeni uslova? | **Parovi** · [odgovori.csv](odgovori.csv) | Upit i promjenu jednog faktora. Zabilježeno je 30 poređenja i označena su četiri neispitana pitanja o WAN kašnjenju. |
| Šta se promijenilo kod iste SQL izvedbe? | **Isti SQL** · [po-upitu.csv](po-upitu.csv) | Jedno od 84 poređenja pri promjeni jednog faktora. Obuhvaćeni su i upiti bez druge izvedbe. |
| Čeka li klijent kraće uz regionalnu agregaciju? | **Trajanje** · [stanja.csv](stanja.csv) | Dvije izvedbe u jednom stanju. Za 40 slučajeva dostupni su medijani i rasponi ponavljanja. |
| Šta se vidi kada se promijeni više uslova? | **Više promjena** · [kombinacije.csv](kombinacije.csv) | Jedno od šest poređenja S0 sa S4 ili S5. Pojedinačni doprinos faktora ne može se izdvojiti. |
| Kojim je izvršenjem dobijeno mjerenje? | **Tragovi** · [tragovi.csv](tragovi.csv) | Jedno od 378 izvršenja. CSV povezuje oznaku traga i kontrolne sume s izvornim profilom. U Excelu su uz njih i izmjerene vrijednosti. |
| Kako su planovi spajanja povezani sa zadacima? | **Particije** · [particije.csv](particije.csv) | Jedan region u izvršenju sintetičkog spajanja. Ključ čine brojevi oba posla i particije. |

Ista izvršenja odgovaraju na više pitanja. Brojevi redova u ovim tabelama ne sabiraju se u broj nezavisnih eksperimenata. Strelice uz mjere u listu **Parovi** vode od detalja (D) prema regionalnoj agregaciji (P). U listu **Isti SQL** vode od polaznog do izmijenjenog stanja. Polja bez mjerenja ostaju prazna. Nula je izmjerena vrijednost.

## Šta podaci podržavaju

**Postojanost režima.** Prema [protokolu sintetičkog panela](../../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) svaka od tri izvedbe poredi se s vlastitim polaznim stanjem S0. Stanja S1 do S5 daju 15 poređenja, po pet izvršenja svake izvedbe u svakom stanju.

- Obje agregacije zadržavaju režim u svih deset poređenja. Svih 60 tragova je potpuno.
- Prvobitno povezivanje planova i zadataka ostavilo je četiri poređenja spajanja bez konačnog odgovora. Sačuvani nazivi međurezultata omogućili su naknadno povezivanje svakog od 720 zadataka s njegovim planom. Sva četiri poređenja pokazuju očuvan režim.
- U S4 i koordinatori i radni čvorovi koriste `Merge Join` umjesto `Hash Join` u svih pet ponavljanja. To je jedina promjena režima u 15 poređenja sa S0.

Pri proporcionalnom rastu od S0 do S4 zasebno se provjerava prati li broj bajtova rast broja redova.
U [mjerenjima](../../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/runs-profile.csv)
za svaki SQL oblik i stanje uzima se medijan omjera `B / Rg` u pet ponavljanja (`phase = measured`).
Uz prenos pojedinačnih redova (`gac_fanin`) omjer raste za 1,8%.
Kod regionalne agregacije i nekolociranog spajanja pada s 56,50 na 45,69 bajtova po redu
(−19,1%). Time je u oba slučaja prekoračena tolerancija od 2% za proporcionalnost prenosa.
Samo se kod nekolociranog spajanja mijenja i tip operatora.
Već ta promjena krši [uslov K1](../../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json)
bez obzira na toleranciju iz K2. H3 nije potvrđena prema protokolu.

**Obrazac prenosa.** U naknadnoj analizi porede se dvije izvedbe istog upita. Ispituje se da li regionalna agregacija zadržava prednost u broju dohvata i FDW čekanju u oba stanja. Za provjeru su korištene sve raspoložive izvedbe s detaljima i regionalnom agregacijom za isti upit. U svakom stanju podudaraju se broj redova i kontrolna suma rezultata. U izvršenim planovima provjereno je mjesto agregacije.

| Kontrolisana promjena | Stanja | Nalaz za prenos |
| --- | --- | --- |
| Veći obim uz istu raspodjelu i vezu | S0 → S3, L0 → L2, L0 → L3 | Obje mjere su manje uz regionalnu agregaciju u svih sedam upita kroz 13 poređenja. Četverostruki obim ispitan je na logističkoj shemi. |
| Udio EU raste s 50% na 90% uz isti obim i vezu | S0 → S2, L0 → L1, L2 → L4 | Odnos se održao u sedam upita kroz 13 poređenja. Udio EU u stvarno obrađenim redovima očitan je zasebno. |
| Dodatnih 60 ms uz isti skup podataka i raspodjelu | S0 → S1, L4 → L5, W0 → W60 | U četiri poređenja odnos se održao i vrijeme korijena plana poraslo je više uz detalje. Obuhvaćena su tri upita. Q01 se javlja u dvije postavke. |

Za **Q02, Q04, Q05 i Q06** nema para na dodatnom WAN kašnjenju. Za **TPC-H** postoje samo poređenja iste izvedbe u dva mrežna stanja. Zbog toga se zaključak o regionalnoj agregaciji odnosi na sintetičku i logističku shemu. U panelu W logistički Q01 ima zaseban skup podataka i postavke. Poredi se samo unutar W.

**Granice nalaza.** U 33 od 40 slučajeva klijent kraće čeka na regionalnu agregaciju. U jednom slučaju čeka duže, a u šest se rasponi preklapaju. Pri dodatnom WAN kašnjenju apsolutno FDW čekanje (`t_ost`) raste u svih 14 poređenja iste SQL izvedbe. Za dva spajanja (`repartition_join` i `q13_repart`) rasponi vremena korijena plana se preklapaju. Produženje tog vremena ostaje neodlučeno.

U 50 od 70 jednofaktorskih poređenja logističkog panela L u upoređenim strukturnim obilježjima nema razlike. U 17 se mijenjaju samo slojevi s pojavom *disk spill*-a, u dva se mijenjaju i operatori, a u jednom samo operatori. Kolona `promjena_strukture` opisuje zabilježene razlike. Promjena sloja na kojem je prijavljen *disk spill* dio je definicije režima i sama po sebi ne daje nezavisnu potvrdu dijagnostičke tačnosti.

Broj poređenja s manje dohvata i kraćim FDW čekanjem opisuje prednost u prenosu. Opstanak režima iste izvedbe i prenos naučenih grupa na drugu shemu zasebna su pitanja.

## Šta mjere kolone vremena

Za ocjenu prenosa koriste se broj dohvata i trajanje FDW čekanja u milisekundama (`t_ost`). Udio tog čekanja u vremenu korijena (`u_ost_pct`) zaseban je opis. Stariji naziv `FDW_rezidual_ms_ishod` ostao je u zaglavlju radi kompatibilnosti. Označava smjer promjene trajanja FDW čekanja, a ne njegovog udjela.

## Kako se određuje odgovor

- **Poredak mjera.** Oznaka „manje” traži da i najveće mjerenje u drugoj grupi bude manje od najmanjeg u prvoj. Obrnuti odnos daje „više”. Ako su sve vrijednosti jednake, ishod je „jednako”. Ostala preklapanja daju „neodlučeno”. Odluke se računaju prije zaokruživanja. Ovo je opis posmatranih raspona, bez testa statističke značajnosti.
- **Parovi.** Odgovor je „da” kada su i broj FDW dohvata (`Kf`) i apsolutno FDW čekanje (`t_ost`) manji uz regionalnu agregaciju u oba stanja (u dostupnim stanjima i udio `u_ost_pct` ima isti smjer). Za dodatno pitanje o WAN kašnjenju porede se porasti vremena korijena. Najmanji mogući porast uz detalje (minimum poslije umanjen za maksimum prije) mora biti veći od najvećeg mogućeg porasta uz regionalnu agregaciju. Prikazani porasti su razlike medijana.
- **Isti SQL.** Za obim se provjeravaju broj dohvata i redovi iz baznih skenova. Za raspodjelu se provjeravaju udio EU u tim redovima i njihov ukupni broj. Za WAN se provjeravaju trajanje korijena i apsolutno FDW čekanje (`t_ost`). „Ne” se odnosi na konkretno pitanje. Na primjer, dva dohvata pri oba obima znače „ne” na pitanje raste li broj dohvata. Kod promjena udjela ili kašnjenja provjerava se i jednakost SQL rezultata između stanja. Pri rastu obima rezultat se može promijeniti.
- **Struktura.** Porede se tipovi operatora po slojevima, prisustvo FDW dohvata, regionalne *repartition* razmjene i *broadcast* prenosa te slojevi na kojima su upisani privremeni blokovi. Za *broadcast* se u S i L čita polje `D_bc_status`. U W tog polja nema. Za svih 30 mjerenja iz W provjereni su grafovi međurezultata i odredišta pripremnih podplanova u izvornim tragovima. Nije bilo *broadcast* prenosa.

## Kako pratiti odgovor do izvora

1. U [odgovori.csv](odgovori.csv) izdvojiti Q04, L0 → L3. [Poslovni upit](sql/q04.sql), [izvedba s detaljima](sql/q04_detail.sql) i [izvedba s regionalnom agregacijom](sql/q04_partial.sql) daju kontekst.
2. U [stanja.csv](stanja.csv) za Q04 u L0 oznake `seq` su 18, 37, 55 za D i 24, 42, 54 za P. U L3 su 214, 230, 242 za D i 223, 235, 252 za P.
3. U [tragovi.csv](tragovi.csv) odabrati panel **L** i navedene brojeve. Ključ je uvijek **panel + seq**. Tu su `run_id`, oznaka dokumenta, potpunost slojeva i kontrolne sume SQL-a, rezultata i traga. Isti brojevi u [izvornim profilima L](../../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/runs-profile.csv) daju pojedinačna mjerenja.
4. U [po-upitu.csv](po-upitu.csv) za `q04_partial` i L0 → L3 provjeriti `Kf`, `T_w`, `spill_prije` i `spill_poslije`. Na radnim čvorovima javlja se *disk spill* uz isti broj dohvata.

### Obuhvat i porijeklo

| Panel | Izvor | Mjerenja |
| --- | --- | ---: |
| S · sintetički događaji | [Protokol](../../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json) i [profili](../../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/runs-profile.csv) | 90, po pet ponavljanja |
| L · logistika | [Protokol](../../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/protocol.json) i [profili](../../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/runs-profile.csv) | 258, po tri ponavljanja |
| W · logistika i TPC-H | [Protokol](../../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/protocol.json) i [profili](../../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/runs-profile.csv) | 30, po tri ponavljanja |

Uključena su samo mjerenja (`phase=measured`). Tekst SQL-a iz svakog od 378 zahtjeva provjeren je prema protokolu. [Indeks tragova](tragovi.csv) sadrži njihove identifikatore i kontrolne sume. Sirovi tragovi čuvaju se zasebno.

**Upisi koordinatora.** U izvornim profilima `T_c` obuhvata vanjski plan i lokalne zadatke. [Obračun po regionima](koordinatori.csv) izdvaja i treću stavku, pripremu međurezultata prije pokretanja vanjskog operatora. Njen doprinos uključen je u listove **Tragovi** i **Isti SQL** i u [poređenja po upitu](po-upitu.csv).

Pri regionalnoj agregaciji za Q01 priprema dodaje po 10 blokova u 24 izvršenja iz panela L i W. Za Q05 dodaje po 18 blokova u 15 izvršenja iz panela L. Upisi se ponavljaju u svakom stanju iste izvedbe pa odgovor o promjeni slojeva ostaje isti u sva 84 poređenja.

**Potpunost.** List **Tragovi** čuva izvornu ocjenu. Pri prvom povezivanju 348 tragova imalo je sve slojeve, a za 30 izvršenja `repartition_join` oznaku `actual_worker_plans` dobili su nepovezani planovi. Naknadno su provjereni ulazi sa 32 sharda i raspodjela na 12 particija u svakom regionu. [Obračun po particijama](particije.csv) povezuje svih 23.040 fragmenata s odgovarajućim spajanjem. Upoređeni su i operatori, bazni redovi i upisi radnih čvorova. Ova provjera koristi već snimljene planove. U razvojnom skupu O7 pojedini planovi lokalnih zadataka nisu sačuvani, pa ih [isti postupak ne može obnoviti](../osjetljivost/README.md).

Za poređenje detalja i regionalne agregacije po stanjima dostupna su 264 potpuna traga. Od toga se 244 koriste u poređenjima jednog faktora, a preostalih 20 pripada kombinovanim stanjima S4 i S5. Ostalih 114 obuhvaćeno je poređenjem iste SQL izvedbe kroz stanja.

### Mjere

| Oznake | Značenje |
| --- | --- |
| `Kf`, `Rg`, `B` | Broj FDW dohvata, redovi predati GAC-u i bajtovi na FDW vezi. |
| `t_kor`, `t_ost`, `client_ms` | Vrijeme korijena plana, FDW čekanje i čekanje na klijentu u milisekundama. |
| `u_ost_pct` | `100 × t_ost / t_kor` za svako izvršenje. FDW čekanje uključuje mrežno čekanje, protokol kursora i lokalni rad unutar FDW poziva izvan pripisanog regionalnog izvršavanja. U W je izvorni `u_ost` razlomak. |
| `W`, `EU_pct` | Ukupan broj izlaznih redova baznih skenova i postotak tih redova u EU. Udio redova ne određuje udio trajanja obrade. |
| `D_rep`, `EU_rep_pct` | Bajtovi datoteka regionalne *repartition* razmjene, uključujući lokalne fragmente, i udio EU u tom zbiru. |
| `T_gac`, `T_c`, `T_w` | Broj blokova za *disk spill* na GAC-u, regionalnim koordinatorima i radnim čvorovima. |

### Ponovljiva provjera

Iz direktorija dodatka pokrenuti [provjeri.py](provjeri.py) uz Python 3.11 ili noviji. Dodatni paketi i aktivan klaster nisu potrebni.

```sh
python3 provjeri.py
```

Skripta provjerava [kontrolne sume ulaza](ULAZI.sha256), vezu SQL-a, indeksa tragova i makro-profila, jednakost rezultata u parovima i sva četiri izvedena CSV-a. Za odvojen izvoz u novi direktorij služi `python3 provjeri.py --izvoz novi-obracun`. Excel služi za pregled. Provjera se može ponoviti nad priloženim profilima, obračunom koordinatora i podacima o particijama bez pristupa arhivi sirovih tragova.

### Ponoviti iz snimljenih izvršenja

U [arhivi](../../provenance/ARHIVA.md) paneli S i W nalaze se u cjelini 03,
a panel L u cjelini 07. Iz ovog direktorija, uz instalirane zavisnosti
Citracera, sljedeće naredbe obnavljaju obje tabele. Vrijednost `A` treba
zamijeniti putanjom do raspakovane arhive.

```sh
A=/putanja/do/arhive
S="$A/03-odziv-i-prenos-h3/makro-panel-s0-s5/main/captures"
L="$A/07-nova-mjerenja/h3-logistika/captures"
W="$A/03-odziv-i-prenos-h3/wan-prenos-logistika-tpch/captures"
python3 provjeri.py --wan-tragovi "$W"
PYTHONPATH=../../citracer/src python3 koordinatori.py "$S" "$L" "$W" > obnovljeni-koordinatori.csv
cmp koordinatori.csv obnovljeni-koordinatori.csv
python3 particije.py "$S" > obnovljene-particije.csv
cmp particije.csv obnovljene-particije.csv
```

Opcija `--wan-tragovi` uz redovnu provjeru ponavlja i provjeru prenosa za
pet WAN poređenja iz Tabele 11. Za svaku od pet izvedbi čita po tri
traga bez dodatnog kašnjenja i tri uz kašnjenje od 60 ms.

[Obračun koordinatora](koordinatori.py) učitava svih 378 mjerenja po ključu
`panel + seq` i provjerava identitet svakog traga. [Obračun po particijama](particije.py)
koristi 30 izvornih tragova panela S. Provjerava planove te proizvedene
i pročitane fragmente.
