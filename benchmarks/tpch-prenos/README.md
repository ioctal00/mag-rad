# TPC-H SF=1 na tri logička regiona

Naknadna kampanja donosi dva potpuna traga izvornog Q16, provjeru deset izostavljenih putanja i odvojene probe skupovnih SQL oblika, opisane u [dopunskim mjerenjima na SF=1](dopuna-sf1/README.md). Pregled svih ključnih SQL upita rada dostupan je u [glavnom katalogu SQL upita](../KATALOG-UPITA.md).

Za završnu provjeru obuhvata pripremljeni su razlaganje greške balansiranja i tabela obuhvata za sva 22 upita (`zavrsna-provjera/obuhvat.csv`), uz pripadajuću skriptu za [obračun obuhvata](zavrsna-provjera/pripremi.py).

[Zaključani protokol](PROTOKOL.md) određuje referentne odgovore, tri tehnička pilota i dva ponavljanja 22 predloška za provjeru prenosa balansiranog i prirodnog kataloga. [Rezultati i prenosivi obračun](../../dokazi/09-tpch-prenos/README.md) koriste male sačuvane tabele, dok sirovi dokazi, privatne konfiguracije i radni zapisi ostaju izvan kompaktnog javnog paketa.

Naknadni panel koristi isti SF=1 i duži vremenski rok za prethodno vremenski ograničene upite. Dokumentovani su mrežni brojači za svih deset čvorova, operativni zapisi i zaseban obračun u [protokolu produženog mjerenja](produzeni/PROTOKOL.md) i [rezultatima mrežnog panela](../../dokazi/10-tpch-mreza/README.md).

## Provjera popravke FDW instrumentacije

U prvom panelu PostgreSQL je na GAC-u zabilježio signal 11 pri izvršenju upita Q2, Q16 i Q20. Adrese iz sva tri incidenta u tada učitanoj biblioteci pripadaju funkciji `citracer_rescan_foreign_scan`. Kada više referenci u planu vodi do istog stanja operatora `Foreign Scan`, Citracer je mogao dvaput zamijeniti njegovu funkciju za ponovno skeniranje. Druga zamjena sačuvala je prvu Citracerovu funkciju kao izvornu, pa je pri ponovnom skeniranju pozivala samu sebe. Popravka registruje svako stanje operatora jednom i čuva izvornu funkciju `postgres_fdw`. Detalji su zabilježeni u [zapisima ranijih padova](../../dokazi/09-tpch-prenos/incidents.json), [ispravci u ekstenziji](../../citracer/extensions/citracer_pg/src/fdw_network.c) i [regresijskom testu u PostgreSQL-u](../../citracer/tests/native/README.md#fdw-callback-registration).

Nakon instalacije popravljene biblioteke na deset čvorova svaki pogođeni upit izvršen je jednom nad istom SF=1 populacijom od 8.661.245 redova, uz iste SQL parametre i rok od 600 s. Za završene upite provjereni su broj redova i SHA-256 multiskupa prema nezavisnom izvršenju na jednoj PostgreSQL instanci. Q16 je za 2,36 s vratio 18.315 redova uz potpun trag. Q2 je za 12,05 s vratio 100 redova, pri čemu je GAC zabilježio 5.080 ponovnih skeniranja, ali rekonstrukcija nije jednoznačno povezala sve regionalne pozive s FDW granama. Q20 je na SF=1 dosegao 600 s bez konačnog odgovora. Referentne vrijednosti i otisci arhiva čuvaju se u [referentnim odgovorima na SF=1](../../dokazi/09-tpch-prenos/oracle.json) i [ishodima provjere popravke](provjera-ispravke-fdw.json).

Isti Q20 dodatno je izvršen nad zasebnom DBGEN populacijom na SF=0,01 (86.805 redova) uz istu topologiju. Za 331,66 s vratio je četiri reda čiji se potpis podudara s referencom za tu populaciju. GAC je registrovao 24.000 ponovnih skeniranja, dok su tri regionalna koordinatora i šest workera dostigli granicu od 4.096 događaja po čvoru, zbog čega nije rekonstruisan potpun trag. Tokom oba mjerna prozora zapisi svih deset čvorova pokazuju nula padova procesa ili ponovnih inicijalizacija baze. Za sva četiri pokušaja sačuvana su mjerenja prometa između workera, workera i regionalnih koordinatora te regionalnih koordinatora i GAC-a. Ova pojedinačna izvršenja služe funkcionalnoj provjeri popravke i sažeta su u [zapisu mjerenja i obuhvata](provjera-ispravke-fdw.json).

## Porijeklo

Korišteni su DBGEN i QGEN iz direktorija `TPC-H-V3.0.1/dbgen` na commitu `2735b06a601f7f9b81012342e258a1712b7a904b`. Binarni generator u tom direktoriju prikazuje verziju **3.0.0**. Korišten je deterministički SF=1, a zadržani su otisci izvora i svake ulazne datoteke. DDL i rasponi particija zapisani su uz postupak učitavanja u skriptama [load.py](load.py) i [common.py](common.py). Izvorni izvori dostupni su kroz [repozitorij korištenog paketa](https://github.com/avamingli/pg_tpch/tree/2735b06a601f7f9b81012342e258a1712b7a904b) i [TPC-H specifikaciju](https://www.tpc.org/TPC_Documents_Current_Versions/pdf/TPC-H_v3.0.1.pdf).

Za nezavisnu regeneraciju u zasebnoj kopiji tog commita naredne komande iz direktorija `TPC-H-V3.0.1/dbgen` stvaraju osam tabela u novom privremenom direktoriju i ispisuju parametrizirani Q9. Ispisane SHA-256 sume mogu se uporediti sa sačuvanim vrijednostima u [otiscima ulaznih tabela](../../dokazi/09-tpch-prenos/source-tables.json).

```sh
make
tpch_podaci=$(mktemp -d)
DSS_CONFIG="$PWD" DSS_PATH="$tpch_podaci" ./dbgen -s 1
sha256sum "$tpch_podaci"/*.tbl
DSS_CONFIG="$PWD" DSS_QUERY=queries ./qgen -r 271828 -s 1 9
```

## Podaci i sva 22 upita

U referentnoj populaciji tabele `region`, `nation`, `supplier` i `customer` imaju redom 5, 25, 10.000 i 150.000 redova, dok tabele `part`, `partsupp`, `orders` i `lineitem` imaju 200.000, 800.000, 1.500.000 i 6.001.215 redova. Na svakom regionu čuva se njegov raspon ključeva, a parovi `orders` i `lineitem` te `part` i `partsupp` dijele odgovarajuće granice i ključ raspodjele. Tačne rezove, indekse i potvrđenu raspodjelu navode [SHA-256 tabela](../../dokazi/09-tpch-prenos/source-tables.json), [redovi po tabeli i regionu](../../dokazi/09-tpch-prenos/population.json), [skripta za učitavanje](load.py) i [granice ključeva](common.py).

Svaki od glavnih upita Q1 do Q22 ima tri SQL datoteke istog imena, od `q01.sql` do `q22.sql` (izvorni QGEN izlaz, naredbu za GAC i naredbu za referentne tabele), a ista podjela postoji za pilot Q1, Q9 i Q21. Glavni panel koristi sjeme 271828, dok pilot koristi 1973. Imena, otisci i redoslijed povezani su u manifestima [LOCK.json](../../dokazi/09-tpch-prenos/LOCK.json) i [schedule.json](../../dokazi/09-tpch-prenos/schedule.json).

Za ponovnu izradu SQL-a dovoljni su prethodno opisani generator `qgen` (smješten na očekivanoj lokalnoj putanji `local/tpch-sf1-prenos/src/pg_tpch/TPC-H-V3.0.1/dbgen/qgen`) i Python okruženje s bibliotekom `pglast==8.9`. Sljedeći postupak iz korijena repozitorija generiše datoteke u novi privremeni direktorij i provjerava svaku od 75 datoteka prema otisku zaključanom prije pilota:

```sh
python3 - <<'PY'
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, 'benchmarks/tpch-prenos')
from render import query

out = Path(tempfile.mkdtemp(prefix='tpch-sql-'))
locked = json.loads(Path('dokazi/09-tpch-prenos/LOCK.json').read_text())['files']
for phase, seed, questions in [('main', 271828, range(1, 23)), ('pilot', 1973, [1, 9, 21])]:
    for q in questions:
        for kind, statement in query(q, seed).items():
            name = Path(phase, kind, f'q{q:02}.sql')
            data = statement.encode('utf-8')
            assert hashlib.sha256(data).hexdigest() == locked[f'local/tpch-sf1-prenos/sql/{name}']
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(data)
print(out)
PY
```

Obuhvat za sva 22 upita prati se od prva dva pokušaja do konačnog statusa kroz tri izvora. Za prvobitni panel `coverage.csv` daje po jedan red za sva 22 upita, produženi panel navodi svako od 38 izvršenja na 19 upita, dok je za preostala tri upita (Q2, Q16 i Q20) završni funkcionalni test zabilježen u manifestu popravke. Dopunsko regionalno spajanje ima vlastiti SQL i referentni rezultat. Pripadajući dokazi su [početni obuhvat](../../dokazi/09-tpch-prenos/coverage.csv), [produženi panel](../../dokazi/10-tpch-mreza/izvrsenja.csv), [provjera popravke](provjera-ispravke-fdw.json) i [SQL regionalne kontrole](../../dokazi/10-tpch-mreza/regionalno-spajanje.json).

## Nastavak postojećeg mjerenja

Iz korijena repozitorija stanje kampanje može se očitati tokom izvođenja:

```sh
python3 benchmarks/tpch-prenos/resume.py status
```

Naredba `resume.py continue` koristi izvorni plan, radni checkpoint i već prihvaćene snimke poslije prekida. Dok raniji proces drži zajednički lock, status prikazuje trenutnu stavku, `run_id` i fazu. Obnova provjerava slobodan kontroler, vlasništvo shema i njihovu zavisnost od drugih objekata, a poslije potvrđene obnove nastavak prepoznaje završenu kampanju. Operativne odluke poslije pada ekstenzije čuvaju se uz svaki pogođeni pokušaj i u [zabilježenom uslovu za prekid](stop-conditions.json).

## Obrada

Generator SQL-a bilježi izvorni QGEN tekst s krajevima redova normalizovanim na LF i PostgreSQL verzije s kvalifikovanim imenima, a za prepoznavanje relacija koristi `pglast 8.9`. Referentni čitač računa potpis na jednoj instanci, dok kontroler serijski izvršava raspored. Modeli su naučeni isključivo na skupu D1, a obračun daje rezultate po fizičkoj osobini, predlošku i sjemenu. Za provjeru nalaza na drugom računaru dovoljan je dokazni paket, dok su alati obrade [generator SQL-a](render.py), [referentni čitač](oracle.py), [izvršni program](collect.py), [fiksiranje modela](freeze.py) i [analiza tragova](analyze.py).
