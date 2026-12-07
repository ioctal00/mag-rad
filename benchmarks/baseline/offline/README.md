# Rekonstrukcija prije optimizacije

Datoteka [uzorci.csv](uzorci.csv) navodi tačnih 50 paketnih datoteka kolektora iz arhivskog eksperimenta `collector-overhead-v1`, u izvornom redoslijedu izbora. Svaki red povezuje putanju unutar vanjske arhive, SHA-256 sumu, veličinu, broj događaja i izvorna mjerenja. Putanje i opažanja potiču iz `offline-results.csv`, a veličine i otisci iz `source-bundle-index.csv`. Tih 50 ulaza izabrano je iz 184 snimka, oba izvorna CSV-a navedena su u [manifestu izvora](../izvori.csv), dok sadržaj paketa ostaje u arhivi.

**Za buduće izmjene pozadinskog koda referentna tabela je [monorepo-prije.csv](monorepo-prije.csv).** Svih 50 arhivskih ulaza učitano je, rekonstruisano, validirano i obrađeno do fizičkog obračuna (`execution account`) na aktivnom kodu ovog repozitorija. Opažanja se povezuju po `sha256` otisku ulaza, dok drugi otisak, `account_sha256`, identifikuje čitav proizvedeni obračun nakon stabilnog JSON zapisa. Validacija provjerava strukturni ugovor traga, a za izmjenu koja utiče na ostala polja traga njihov sadržaj provjerava se zasebno.

| Zapis | Identitet koda i okruženje | Obuhvat |
| --- | --- | --- |
| [Arhivski sažetak](summary.json) | Manifest kampanje navodi izvorni Citracer commit `2cce9fd678b6c24437ac4671bc23fee5a8a12abb`, ekstenziju 0.7.0 i sjeme panela 20260829. | 50 pojedinačnih opažanja. Medijan 2.185,38 ms, medijan vršnog RSS-a 73.958 KiB. Izvorni CSV ima prazno polje `account_schema`. |
| [Monorepo prije izmjene](monorepo-prije.csv) | 20. 11. 2026., commit `28c1d5dc7e4bdc28553f199d15da3a58ecce2694`, Git stablo komponente `citracer/` `cc1bc40c1b80ee847f30caa22782fe814c0ec99a`. Komponenta je bila čista. | Istih 50 ulaza. Medijan 2.114,12 ms (raspon od 991,47 do 10.525,52 ms) i medijan vršnog RSS-a 72.024 KiB. Za svaki izlaz sačuvani su otisak, shema traga i shema obračuna. |

Lokalni prolaz trajao je od 22:18 do 22:21 CET. Pokrenut je serijski pod sistemom Linux `6.6.87.2-microsoft-standard-WSL2`, Python 3.12.3, na procesoru AMD Ryzen 7 2700 sa 16 dostupnih logičkih procesora i 16 GiB RAM-a. Procesi su koristili podrazumijevani raspored operativnog sistema. Ulazi su pročitani radi provjere SHA-256 neposredno prije serije, a za svaki ulaz pokrenut je po jedan novi proces uz `PYTHONHASHSEED=0`. Sat obuhvata čitanje JSON-a, izgradnju traga, validaciju i izgradnju obračuna, dok se pokretanje interpretera, uvoz modula i računanje izlaznog potpisa odvijaju izvan mjernog intervala. RSS predstavlja najveću rezidentnu memoriju procesa do završetka obračuna, kako definiše [skripta za mjerenje](izmjeri.py).

Historijski izvršni program koristi iste imenovane faze, ali čita vršni RSS nakon dodatnog izdvajanja broja događaja. Verzije obrade i uslovi računara također se mogu razlikovati, pa dva sačuvana medijana sama po sebi ne utvrđuju ubrzanje. Svaki medijan opisuje 50 različitih ulaza s jednim opažanjem po ulazu. Za malu očekivanu razliku potrebno je prikupiti više prolaza na svakom buildu i izmjenjivati njihov redoslijed.

## Ponavljanje na izmijenjenom kodu

Iz korijena repozitorija, na istom računaru i s istim Python interpreterom, pokreću se sljedeće naredbe:

```sh
mkdir -p local
python3 benchmarks/baseline/offline/ponovi.py local/offline-poslije.csv
python3 benchmarks/baseline/offline/uporedi.py \
  benchmarks/baseline/offline/monorepo-prije.csv local/offline-poslije.csv
```

Za arhivu na drugoj lokaciji prvoj naredbi dodaje se argument `--archive /putanja/do/arhive`. Program prije mjerenja provjerava svih 50 ulaza i upisuje po jedan red nakon svake uspješne obrade. Zahtijeva novu izlaznu datoteku kako bi prekinuti prolaz ostao sačuvan. Poređenje provjerava ulaze, redoslijed, verziju Pythona, sheme i izlazne otiske prije računanja uštede. Ako namjerna promjena ispravlja sadržaj obračuna, prvo se opisuje i provjerava izmijenjena semantika, a vrijeme se tada odnosi na novi izlazni ugovor. Za čistu optimizaciju pozitivna razlika `prije - poslije` znači uštedu na istom ulazu.
