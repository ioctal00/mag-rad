# Prenos na logističku shemu, 22. novembar 2026.

DRF je prepoznao mjesto agregacije u svih šest novih poslovnih pitanja, u obje realizacije i oba regiona. U zadatku očuvanja planskih činjenica puni FCM zadržao je prednost nad tvrdim modelima. Osnovna kontrola, koja svakom slučaju dodjeljuje učestalosti iz starog korpusa, ostvarila je gotovo jednaku i brojčano manju grešku.

## Izvedeni dizajn

| | Tehnički pilot | Glavno mjerenje |
| --- | ---: | ---: |
| Pošiljke ukupno, pola u EU i pola u US | 4.096 | 125.000 |
| SQL oblici | 18 | 18 |
| Ponavljanja po obliku | 1 | 2 |
| Potpuni snimci, rezultat potvrđen prema nezavisnom proračunu | 18/18 | 36/36 |

Pilot je prethodio glavnoj kampanji. Svi parovi Q01–Q06 imali su u oba regiona predviđenu razliku u stvarnom planu. Svaki od 54 snimka sadržavao je dvije dokazane regionalne putanje. Za šest uparenih pitanja H1 koristi obje realizacije. H2 koristi samo `detail` za svih 12 pitanja. Šest stanja služi za obje analize. Pilotske vrijednosti ne ulaze u skorove. Redoslijed glavnih mjerenja zaključan je prije prvog pilotskog zahtjeva. [Redoslijed, identiteti snimaka i kontrolne sume](snimci.csv) · [Operativni protokol](protokol.json)

Na PostgreSQL-u 18.4 i Citus-u 14.0-1 svaka regija ima dva workera i po 16 kolociranih shardova za pošiljke, skeniranja i reklamacije. Glavni skup ima 437.500 skeniranja i 24.435 reklamacija. Upiti koriste postojeće FDW veze i izolovane eksperimentalne sheme u postojećim bazama, sa `fetch_size=1000`, `work_mem=64MB`, `hash_mem_multiplier=2`, isključenim lokalnim paralelizmom te bez dodanog mrežnog kašnjenja. Na svakom od šest izvršnih regionalnih čvorova provjerene su postavke u novoj sesiji. Na GAC-u su poslane kao postavke svake izvršne sesije. Nakon kampanje uklonjene su kreirane sheme. Poređenje početnog i završnog stanja potvrdilo je postavke uloga i mrežne redove na svih deset čvorova.

## H1. Prepoznavanje mjesta agregacije

Stvarna oznaka dolazi iz izvršenog plana. GAC u oba slučaja izvršava završni zbir. Kod regionalne predagregacije prije FDW prenosa postoji i grupisani zbir u internom Citus planu koordinatora. Kod druge realizacije GAC prima pojedinačne vrijednosti. Prvih šest pitanja nema unutrašnju agregaciju koja bi se mogla zamijeniti za taj ciljni zbir.

| Zamrznuta reprezentacija | Tačno | Pogrešno | Nerazriješeno | Nedostupno |
| --- | ---: | ---: | ---: | ---: |
| DRF = W/R | 24 | 0 | 0 | 0 |
| W, osnovne emisije skeniranja workera | 0 | 0 | 24 | 0 |
| R, emisije korijena regionalnog plana | 18 | 6 | 0 | 0 |
| Par (W, R) | 18 | 6 | 0 | 0 |
| Klijentsko trajanje | 12 | 12 | 0 | 0 |

DRF iznosi 1,00–6,72 kada GAC prima pojedinačne vrijednosti i 412,80–9.994,44 kada prima regionalne međuzbirove. Dvije historijske reference za sam W imaju istu koordinatu, pa postupak svuda vraća nerazriješeno. Klijentsko trajanje svim slučajevima dodjeljuje regionalnu predagregaciju. To odgovara 6/12 tačnih globalnih odluka. Trajanje je zajedničko za obje putanje tog izvršenja. Prema paru (W, R), DRF je ispravio šest odluka i zadržao ishod preostalih 18. Ta prednost pripada postupku s unaprijed fiksiranim referencama. Omjer je potpuno određen svojim operandima. [Svaka odluka, operandi, DRF i medijan trajanja](h1.csv)

## H2. Očuvanje činjenica i rekonstrukcija koordinata

Svi modeli koriste iste 24 stanje–region putanje iz 12 poslovnih pitanja. Svako pitanje ima jednaku težinu. Modeli koriste historijske centre, skale i dekodere. MSE je srednja kvadratna greška prema četiri binarne planske činjenice. MAE je srednja apsolutna greška rekonstrukcije šest standardizovanih koordinata. Niža vrijednost je bolja. Osnovna kontrola predviđa samo učestalost planskih činjenica.

| Model | Stari korpus, MSE | Logistika, MSE | Stari korpus, MAE | Logistika, MAE |
| --- | ---: | ---: | ---: | ---: |
| Puni FCM | 0,10781 | 0,12245 | 0,460 | 0,616 |
| Tvrdi FCM | 0,11432 | 0,13956 | 0,363 | 0,437 |
| K-means | 0,11483 | 0,13956 | 0,384 | 0,471 |
| Osnovna kontrola | 0,13924 | 0,12213 | — | — |

Na novoj shemi puni FCM smanjuje MSE za 0,01711 u odnosu na oba tvrda modela. Na starom je panelu prednost iznosila 0,00651 prema tvrdom FCM-u i 0,00702 prema K-meansu. U odnosu na osnovnu kontrolu ranija prednost od 0,03143 izostaje. Kontrola ima za 0,00032 manju grešku. Razlika je opisna. Stara procjena izostavljala je jedno pitanje i ponovo učila model na preostalim pitanjima. Nova procjena projektuje drugu shemu na model naučen na cijelom starom skupu. To ograničava pripisivanje promjene samoj shemi. Poredak tri rekonstrukcije prema MAE ostao je isti. [Stara evaluacija činjenica](../../../dokazi/04-h2-grupisanje/path-clustering-v2/README.md) · [Stara evaluacija rekonstrukcije](../../../dokazi/04-h2-grupisanje/path-description-fidelity-v1/scores.csv)

Među 24 putanje worker JOIN javlja se na 16. Privremeni upis koji potvrđuje operatorski spill na workeru ili koordinatoru te agregacija u vanjskom regionalnom planu imaju po 0 pozitivnih oznaka. Posljednja oznaka koristi isti opseg `regional_plan` kao izvorni H2. Unutrašnji Citus korak koordinatora zaseban je planski opseg. Osjetljivost na pozitivan spill i učinak pri istovremenoj pojavi više ciljnih činjenica ostaju otvoreni. U unaprijed izdvojenim složenijim pitanjima Q07–Q12 MSE iznosi 0,09717 za kontrolu, 0,10104 za oba tvrda modela i 0,10211 za puni FCM. [Prognoze i oznake svake putanje](h2.json) · [Rezultati po pitanju i planskoj činjenici](summary.json)

Za zaključak rada ovaj panel podržava prenos DRF-a na jedan precizno definisan zadatak i jednu dodatnu sintetičku shemu. U H2 ishod zavisi od cilja, izbora pitanja i poredbene metode. Jedan obim, dva ponavljanja i navedena raspodjela planskih činjenica ograničavaju generalizaciju. Pitanje dijagnostičke trijaže i prenos pri promjeni obima zahtijevaju zaseban dokaz.

## Ponovni obračun

Iz korijena monorepozitorija sljedeća komanda koristi zadržane regionalne mjere, planske oznake i zamrznute modele. Izlazni direktorij sadrži pojedinačne odluke, prognoze i sažetak.

```sh
paket=benchmarks/prenos-logistika-v1/rezultati-r2
python3 "$paket/ocijeni.py" "$paket/putanje.jsonl" /tmp/logistika-r2-provjera
(cd "$paket" && sha256sum -c SHA256SUMS)
```

[72 regionalna opažanja iz 36 glavnih tragova](putanje.jsonl) sadrže SHA-256 izvornog traga, planske dokaze, operande i šest koordinata. Svaka arhiva pod `local/logistika-prenos-r2/runs/<phase>-<rep>-<state>/capture.tar.gz` vezana je za izvorno izvršenje na kontroleru preko manifesta snimaka. Dnevnik, izvršeni SQL, početni i vraćeni uslovi te skripte učitavanja nalaze se pod `local/logistika-prenos-r2/`.

[Izdvajanje putanja](izdvoji.py) koristi historijske funkcije i formulu za svaki pokazatelj. U ovoj verziji ekstenzije polje `block_size` u zapisu ciljnog backenda vraća 0. Za preračun stvarno opaženih temp blokova u bajtove korištena je veličina bloka iz zapisa `pg_settings` odgovarajućeg čvora u istom tragu, s oznakom `context=internal`. Isti zapis backenda sadrži i nule za budžetske postavke u provjerenom glavnom snimku. Dokaz o budžetu zato dolazi iz postavki uloga i provjera novih sesija, uključujući upit od koordinatora do workera. Budžet nije koordinata zamrznutog modela. Preračun veličine bloka i prepoznavanje internog Citus plana provjereni su na pilotu prije glavne kampanje. Na mašini sa sačuvanim arhivama i historijskim Python okruženjem ponovno izdvajanje pokreće se komandom `~/eldin/master-regimes/.venv/bin/python "$paket/izdvoji.py" 'main*'`.
