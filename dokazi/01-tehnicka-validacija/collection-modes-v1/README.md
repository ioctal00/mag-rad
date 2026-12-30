# Collection Modes V1

Kontrolisana evaluacija dva implementacijska pristupa Citracerovom cilju:
objediniti fizičke dokaze jednog distribuiranog SQL izvršenja.

**Završeno:** 48 mjerenih izvršenja i 24 zagrijavanja. Ekstenzijski profil
u ovoj konfiguraciji ima 32,9–67,3% veće medijansko SQL vrijeme.
[Rezultati i graf](results/README.md),
[provjera izvora i vraćenog stanja](results/data/verification.json).

Logovski prototip nije ugrađeni PostgreSQL profiler niti još implementira
cijeli produkcijski TIR ugovor. Ekstenzijski put i dalje koristi postojeće
planove i auto_explain, uz svoje događaje i mjere.

U osnovnom kodu već postoje `postgres_hook_events` i `postgres_auto_explain`
kolektori, uz izbor kroz pripremu zahtjeva i `require_hook_capture`.
Ovaj eksperimentalni adapter nije potpuna evaluacija tog fallback režima.
SQL vrijeme je uporediva granica, a ukupno vrijeme dva identično
integrirana kontrolerska pipelinea nije predmet mjerenja.

- [Protokol prije mjerenja](PROTOCOL.md)
- [Objašnjenje sistema i odluke](../../../master-regimes-thesis/docs/pokazatelji/06-native-poredjenje/NACINI-PRIKUPLJANJA.md)
- [Napredak](../../../master-regimes-thesis/docs/pokazatelji/06-native-poredjenje/PROGRESS-NACINI.md)

## Lokalni test

```bash
python3 -B -m unittest discover -s experiments/collection-modes-v1 -p test_modes.py
```

Runner traži postojeći infrastrukturni env i inventory. Prije SSH rada
obavezna je `make configure-env-check` provjera u infra repozitoriju.
Živi runner mijenja konfiguraciju i restartuje baze, pa se ne pokreće
u sklopu offline reprodukcije ili testova.

## Offline reprodukcija

```bash
python3 -B experiments/collection-modes-v1/analyze.py \
  --source ../master-regimes-infra/generated/final-evidence/collection-modes-v1/main-02 \
  --out /tmp/collection-modes-replay
python3 -B experiments/collection-modes-v1/verify.py \
  --summary /tmp/collection-modes-replay/data/summary.json \
  --source ../master-regimes-infra/generated/final-evidence/collection-modes-v1/main-02 \
  --postflight ../master-regimes-infra/generated/final-evidence/collection-modes-v1/postflight-main.json \
  --out /tmp/collection-modes-verification.json
```

Izlazni folder mora biti nov. Sirovi dokazi su u infra `generated/`
paketu. Ne čuvaju se redovi rezultata niti server env datoteke.
Izvorne konfiguracijske datoteke privremeno se čuvaju samo na serverima
i vraćaju uz provjeru kontrolne sume. U paket ulaze samo njihove sume.
Tehnički i prekinuti pokušaji ostaju sačuvani, van glavnih mjerenja.

Primarno poređenje vremena ne uključuje pripremu, prenos ili izgradnju
TIR-a. Zasebni offline parser radi inventar planova, ne cijeli TIR.

## Granica vremenskih podataka

Mjereni deployment ne prenosi GAC `executor_timing` u collector-bundle.
Lokalni assembler već ima prenošenje tog polja, ali deployment se tokom
kampanje ne mijenja. Taj nedostatak projekcije ostaje vidljiv u sažetku.
SQL vrijeme dolazi iz zajedničkog PsqlQueryExecutor-a, a ne iz tog polja,
pa nije izgubljeno. Paket nije dokaz potpune vremenske reprezentacije
cijelog traga niti prednosti vremenske preciznosti nad logovskim putem.
