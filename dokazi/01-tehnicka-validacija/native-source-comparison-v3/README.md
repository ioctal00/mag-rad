# Poređenje cijelog izvršnog lanca

Ovaj eksperimentalni adapter ponovo implementira dio Citracerove
funkcije nad standardnim izvorima. Nije gotov PostgreSQL profiler.
[Dva pristupa prikupljanju](../../../master-regimes-thesis/docs/pokazatelji/06-native-poredjenje/NACINI-PRIKUPLJANJA.md)
objašnjavaju arhitektonski izbor i zasebno poređenje troška.

**Završeno:** standardni izvori s dodatnim adapterom i Citracer daju isti
rezultat za ispitane putanje do worker naredbi. Repartition identiteti
također se mogu rekonstruisati iz standardnih logova. Posebno su provjerena
dodatna Citracerova mjerenja ciljnih datoteka.

[Tumačenje i mapa dokaza](../../../master-regimes-thesis/docs/pokazatelji/06-native-poredjenje/END-TO-END.md)
odvajaju taj nalaz od tvrdnje da su svi mjerni ugovori alata ekvivalentni.
[Numerički pregled](results/README.md) ima četiri glavna slučaja,
a CSV i JSON čuvaju i prvobitni kratki konkurentni pokušaj.

## Redoslijed čitanja

1. [Protokol](PROTOCOL.md) definiše slučajeve i mjerne opsege.
2. [Potvrda konkurencije](CONCURRENCY.md) objašnjava zašto je potrebna zasebna dopuna, bez zamjene prvih izvora.
3. [Analiza](analyze.py) čita izvorne logove i neizmijenjene produkcijske grafove.
4. [Objava rezultata](publish.py) generiše mali CSV, JSON i LaTeX tabelu.
5. [Testovi](test_comparison.py) provjeravaju pravila razdvajanja i obračuna.

Izvorni kod ne mijenja produkcijski Citracer. Testni observer je zaseban
modul i uklanja se poslije kampanje. Njegov izlaz nije ulaz native
postupku. Native kontrola znači bez aktivnog Citracera, ne bez testne
reference. Ovdje se ne porede performanse.

## Offline reprodukcija

Iz korijena Citracer repozitorija, uvijek u novo odredište:

```sh
python3 -B experiments/native-source-comparison-v3/analyze.py \
  --source ../master-regimes-infra/generated/final-evidence/native-source-comparison-v3/main-01 \
  --out /tmp/native-v3-main-replay
python3 -B experiments/native-source-comparison-v3/analyze.py \
  --source ../master-regimes-infra/generated/final-evidence/native-source-comparison-v3/concurrency-confirmation-01 \
  --out /tmp/native-v3-concurrency-replay
python3 -B experiments/native-source-comparison-v3/publish.py \
  --main /tmp/native-v3-main-replay/summary.json \
  --supplement /tmp/native-v3-concurrency-replay/summary.json \
  --postflight ../master-regimes-infra/generated/final-evidence/native-source-comparison-v3/postflight-01.json \
  --out experiments/native-source-comparison-v3/results --check
python3 -B -m unittest discover -s experiments/native-source-comparison-v3 -p 'test_*.py'
python3 -B experiments/native-source-comparison-v3/verify.py \
  --summary experiments/native-source-comparison-v3/results/data/summary.json \
  --source-root ../master-regimes-infra/generated/final-evidence/native-source-comparison-v3 \
  --out /tmp/native-v3-verification-replay.json
```

Ove naredbe ne izvršavaju SQL. `run.py` i `postflight.py` koriste aktivnu
infrastrukturu i nisu potrebni za ponovno računanje nalaza.

## Izvori pravila

- PostgreSQL 18.4 `ExecInitAppend` inicijalizira podržane podplanove njihovim redom. [Izvorni kod](https://raw.githubusercontent.com/postgres/postgres/REL_18_4/src/backend/executor/nodeAppend.c)
- Izvorni PostgreSQL `execMain.c`, `postgres_fdw.c` i `connection.c` obrazlažu inicijalizaciju subplanova i dodjelu kursora, kako je već provjereno u v2 panelu.
- Citus `connection_configuration.c` formira worker application_name iz GPID-a. `backend_data.c` definiše GPID i javne funkcije identiteta.
- Citus `distributed_intermediate_results.c` konstruiše `fetch_intermediate_results` pozive s identitetima fragmenata, izvornim hostom i portom.
- Citus `multi_explain.c` eksplicitno ograničava prikaz task detalja repartition upita.

Citus kod je provjeren u autorovom lokalnom izvoru
`/home/mirna/general/citus/src/backend/distributed/`. Zaključak se oslanja
na stvarno sačuvane izvršne zapise, ne samo na pretpostavljeno ponašanje koda.
