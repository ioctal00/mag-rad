# Snimljena izvršenja i skupovi podataka

Četiri [evaluacijske bilježnice](../evaluacija/README.md) koriste podatke
iz repozitorija. ZIP je potreban za pregled pojedinačnih snimaka i ponovno
izdvajanje očitanja iz planova izvršavanja.

## Koje datoteke odabrati

Za cijeli skup iz [javne mape na Google Driveu](https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link)
potreban je **jedan ZIP**. Datoteka `citracer-tragovi-i-podaci-2026.12.23.zip`
(8.867.204.553 bajta) sadrži snimke i podatke. Za [provjeru](#provjera)
preuzmite i `citracer-tragovi-i-podaci-2026.12.23.zip.sha256` (107 bajtova).
Ona sadrži samo kontrolnu sumu i naziv ZIP-a.

ZIP sadrži svih devet cjelina. Raspakujte ga u prazan direktorij kratkog
naziva pomoću alata s podrškom za ZIP64. Uz preuzeti ZIP potrebno je još
najmanje 22 GB slobodnog prostora. Datoteke `.tar.gz` i `.json.gz` unutar
arhive ostavite zapakovane.

### Ako već imate izdanje od 7. decembra

Raniji ZIP bez datuma obuhvata cjeline 00–06. Uz njega su dovoljne dvije
dopune iz tabele. Obje su već uključene u cjeloviti ZIP od 23. decembra.

| Datoteka | Veličina | Sadržaj |
| --- | ---: | --- |
| `citracer-tragovi-i-podaci-2026.12.23.zip` | 8,87 GB | Cjeline 00–08 u jednom ZIP-u |
| `citracer-tragovi-i-podaci.zip` | 5,78 GB | Izvorno izdanje od 7. decembra, cjeline 00–06 |
| `citracer-07-nova-mjerenja-2026.12.23.zip` | 1,28 GB | Logistički panel, ponovljena izvršenja i kontrole |
| `citracer-08-inventar-2026.12.23.zip` | 1,81 GB | Izvorni tragovi razvojnih i naknadno analiziranih skupova |

Raspakujte dopune uz cjeline 00–06 u isti direktorij. Time dobijate iste
datoteke u cjelinama 00–08 kao iz cjelovitog ZIP-a. Izvorni `README.md`,
`MANIFEST.json` i `SHA256SUMS` u korijenu i dalje opisuju samo cjeline
00–06. Svaka dopuna ima vlastiti popis i kontrolne sume.

## Gdje pronaći izvršenje

| Pitanje | Direktorij u raspakovanoj arhivi | Veza s rezultatima |
| --- | --- | --- |
| Kako je izvedena kampanja od 500 mjerenja? | `02-makro-profil-h1/kampanja-500/` | [Izvršenja O1](../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv), kolone `arhiva` i `arhiva_sha256` |
| Koji su snimci korišteni za H3? | `03-odziv-i-prenos-h3/` za S i W, `07-nova-mjerenja/h3-logistika/` za L | [378 mjerenja](../evaluacija/h3-odgovori/tragovi.csv) po ključu `panel + seq`, [obnova tabela](../evaluacija/h3-odgovori/README.md#ponoviti-iz-snimljenih-izvršenja) |
| Gdje su izvorni i ponovljeni planovi koordinatora? | `08-inventar/` i `07-nova-mjerenja/lokalni-planovi/tragovi/` | [Veza 102 izvršenja](../evaluacija/osjetljivost/lokalni-planovi/izvrsenja.csv) preko `izvor_sha256` i `novi_gz_sha256`, [obračun 86 putanja](../evaluacija/osjetljivost/lokalni-planovi/README.md) |
| Gdje je 18 kontrolisanih parova za H4? | `08-inventar/` | Za svako od [72 izvršenja](../dokazi/02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/trace-index.csv) kolona `trace_sha256` odgovara koloni `trace_json_sha256` u indeksu cjeline 08. |
| Kako se provjerava prenos na logističku shemu? | `04-grupisanje-i-reprezentacije-h2/prospektivni-panel-reprezentacije/` | [Snimci panela L1 i L2](../dokazi/06-reprezentacije-v1/rezultati_live/LIVE_TRACE_INDEX.csv), [postupak](../evaluacija/osjetljivost/README.md#ponavljanje-kontrola-iz-poglavlja-9) |
| Gdje su mjerenja troška i tačnosti? | `07-nova-mjerenja/trosak/` i `07-nova-mjerenja/validacija/` | [Parovi sa snimanjem i bez njega](../dokazi/11-dopunska-validacija/trosak-snimanja-v1/izvrsenja.csv) i [kontrolna očitanja](../dokazi/11-dopunska-validacija/validacija-tacnosti-probe/) |
| Gdje su ulazi za TPC-H i mjerenja na stvarnoj WAN vezi? | `05-tpch-sf1/` i `06-stvarni-wan-transatlantski/` | [TPC-H](../benchmarks/tpch-prenos/README.md) i [dopunska validacija](../dokazi/11-dopunska-validacija/README.md) |

U cjelini 07, `INDEKS.csv` razdvaja mjerenja od zagrijavanja i kontrola.
Na primjer, red `L, 214` u [popisu za H3](../evaluacija/h3-odgovori/tragovi.csv)
vodi do `07-nova-mjerenja/h3-logistika/captures/214/trace-document.json.gz`.
U cjelini 08, `INDEKS.csv` pokriva svih 1.962 reda
[inventara](../benchmarks/reprezentacije-v1/inventar/execution_inventory.csv).
Tu je 1.908 datoteka sa snimcima. Preostala 54 izvršenja već su u
`03-odziv-i-prenos-h3/prenos-logistika/`, pa indeks upućuje na njih.

[Katalog SQLite](../datasets/katalog-izvrsenja/README.md) u cjelini 00
čuva raniji presjek od 4. decembra. Za kasnija izvršenja koriste se navedeni
indeksi. Popis u cjelini 08 slijedi inventar izvršenja odabranih za analizu.
Pojedina zagrijavanja, pilot-probe i kontrole ranijih ogleda ostaju samo u
izvornim tabelama. Različite analize mogu koristiti isto izvršenje.

U [indeksu druge faze](../dokazi/07-faza2-obuhvat/faza2_live/FAZA2_TRACE_INDEX.csv)
početak putanje `local/live-faza2-tpch/` odgovara direktoriju
`04-grupisanje-i-reprezentacije-h2/faza2-obuhvat-tpch/` u arhivi.
Svih 224 paketa zadržavaju izvorne kontrolne sume.

## Provjera

**Prije raspakivanja** uporedite kontrolnu sumu uz ime preuzetog ZIP-a
s [popisom u repozitoriju](ARHIVA.sha256). U direktoriju s cjelovitim
ZIP-om i njegovom datotekom `.sha256` pokrenite sljedeću naredbu
(GNU Coreutils).

```sh
sha256sum -c citracer-tragovi-i-podaci-2026.12.23.zip.sha256
```

Datoteka `SHA256SUMS` na Google Driveu obuhvata sva tri ZIP-a izdanja
od 23. decembra. Ako imate samo cjeloviti ZIP, dovoljna je gornja naredba.

**Poslije raspakivanja** uđite u direktorij koji sadrži cjeline 00–08.
U njemu se nalazi drugi popis `SHA256SUMS`. Kod cjelovitog izdanja
sljedeća naredba provjerava svih 15.550 datoteka.

```sh
sha256sum -c --quiet SHA256SUMS
```

**Samo kod nadogradnje starog izdanja** prethodna naredba provjerava
12.968 izvornih datoteka. Zasebno provjerite i obje dopune.

```sh
(cd 07-nova-mjerenja && sha256sum -c --quiet SHA256SUMS)
(cd 08-inventar && sha256sum -c --quiet SHA256SUMS)
```

## Primjeri upotrebe

Za provjeru Citracera sa snimcima iz cjeline 01 postavite `A` na apsolutnu
putanju raspakovane arhive. Iz korijena repozitorija pokrenite sljedeću
naredbu uz instalirane [zavisnosti](../evaluacija/requirements.txt).

```sh
A=/putanja/do/arhive
(cd citracer && CITRACER_ARCHIVE_ROOT="$A" PYTHONPATH=src:. python3 -m pytest -q tests/test_readiness_panel.py)
```

Za zasebnu [provjeru Q17 i Q22](../citracer/tests/native/README.md#provjera-na-tpc-h-sf1)
koristi se `05-tpch-sf1/tpch-sf1-prenos/`. Ona zahtijeva lokalni PostgreSQL 18
s ekstenzijama. Ostale navedene provjere snimaka mogu se pokrenuti bez baze.

[Pregled po tabelama rada](README-paket-provjere.md) daje izvore za svaki
nalaz. [Manifest referentnih tragova](archived-traces.json) opisuje posebno
izdvojena 22 primjera.
