# SQL upiti, benchmarki i protokoli kampanja (`benchmarks/`)

Ovaj direktorij objedinjuje sve analizirane SQL upite, protokole mjerenja,
skripte za pokretanje serijskih kampanja i pomoćne provjere za poglavlja 5 do 9
i Prilog B magistarskog rada.

## Brza mapa direktorija

| Putanja | Sadržaj |
| --- | --- |
| [`KATALOG-UPITA.md`](KATALOG-UPITA.md) | Glavni pretraživi katalog svih SQL upita i stabilnih ključeva iz rada (`sql:izvjestaj-11-polazni`, `sql:h4-par1-nekolocirano`, `Q01` do `Q09`, `TPC-H Q1` do `Q22`). |
| [`reprezentativni-sql/`](reprezentativni-sql/README.md) | Izdvojeni SQL primjeri vodećih poglavlja i Priloga B. |
| [`baseline/`](baseline/README.md) | Polazna mjerenja za Citracer, tačni SQL ulazi, konkurentni klijenti (`pgbench`) i offline rekonstrukcija. |
| [`rezijski-trosak-upareni/`](rezijski-trosak-upareni/PROTOKOL.md) | Protokol i runner za upareno mjerenje režijskog troška (`ABBA` blokovi) pod jednakim konkurentnim opterećenjem. |
| [`reprezentacije-v1/`](reprezentacije-v1/) | Definicije profila, fiksirani modeli i skripte za komparativnu evaluaciju reprezentacija i grupisana poređenja. |
| [`prenos-logistika-v1/`](prenos-logistika-v1/README.md) | Domenska shema praćenja pošiljki (logistika), nezavisni Python oracle i rezultati kampanje. |
| [`tpch-prenos/`](tpch-prenos/README.md) | Globalna `TPC-H SF=1` pitanja (`Q1` do `Q22`), učitavanje po regionima i provjera mrežnog prometa. |
| [`scripts/`](scripts/) | Pomoćne Python skripte za kampanje (`experiments/`: `journal.py`, `heartbeat.py`, `probe.py`) i benchmarke (`benchmarks/`: `sql_suite.py`, `overlap.py`). |

## Protokol serijskih kampanja

Pri izvođenju serijskih SQL kampanja nad klasterom primjenjuju se sljedeća
pravila radi ponovljivosti i oporavka nakon prekida:

1. **Provjera polaznog stanja:** prije prvog bloka provjeravaju se aktivna
   topologija, kardinalnosti i kolokacija tabela, efektivne postavke sesije i
   uloga (`work_mem`, `fetch_size`, `jit`, `max_parallel_workers_per_gather`),
   učitane ekstenzije te mrežna `tc netem` pravila.
2. **Dnevnik namjere i zaključavanje:** koristi se jedan lock po topologiji;
   prije slanja svakog upita kontroleru zapisuje se namjera u dnevnik
   (`scripts/experiments/journal.py`), a pri nastavku nakon prekida najprije se
   usklađuje zatečeni `run_id` umjesto slijepog ponavljanja.
3. **Zagrijavanje i provjera rezultata:** zagrijavanja (`warmup`) čuvaju se
   odvojeno od mjerenih ponavljanja; svako mjereno izvršenje bilježi `run_id`,
   otisak SQL teksta, potpis rezultata, pokrivenost traga i eventualni gubitak
   događaja.
4. **Povratak na početno stanje:** nakon završetka ili prekida kampanje
   uklanjaju se privremena mrežna i sesijska podešavanja i provjerava se povratak
   na polazni otisak (`scripts/experiments/probe.py`).

## Mjerenje performansi i konkurencije

Pri mjerenju režijskog troška i poređenju buildova:

- **Simetrično smjenjivanje (`ABBA`):** aktivna i neaktivna postavka (ili dva
  builda) izvršavaju se naizmjenično u parnim blokovima radi poništavanja
  linearnog pomaka keša i pozadinskog šuma.
- **Konkurentno opterećenje:** uticaj snimanja na pozadinske klijente mjeri se
  uz isti konkurentni OLAP upit s uključenim i isključenim snimanjem, bilježeći
  trajanje ciljnog upita, propusnost (TPS), greške i 95. percentilnu latenciju
  (`scripts/benchmarks/overlap.py`, `scripts/benchmarks/sql_suite.py`).
- **Odvojene kontrole:** SQL latencija na klasteru i trajanje offline
  rekonstrukcije traga uvijek se mjere i prikazuju odvojeno, uz čuvanje svih
  pojedinačnih ponavljanja.
