# Citracer

Ovaj direktorij obuhvata backend, PostgreSQL 18 C ekstenziju (`citracer_pg`),
agent čvora i centralni kontroler za distribuirano praćenje, fizički obračun i
diferencijalno poređenje SQL izvršenja nad federacijom PostgreSQL i Citus.

```sh
uv sync --locked
uv run citracer --help
PYTHONPATH=src:. python3 -m pytest -q
```

Osnovni Python paket nema vanjske runtime zavisnosti. Pokretanje testova
zahtijeva `pytest`, pri čemu se potpuno izolovano okruženje dobija komandom
`uv run --with pytest pytest -q`.

## Offline obrada traga

```sh
citracer build bundle.json -o trace.json
citracer validate trace.json
citracer account trace.json -o account.json
citracer account-diff before-trace.json after-trace.json -o diff.json
```

Komanda `account-diff` prima kanonske tragove (`trace.json`), a ne gotove
obračunske JSON datoteke. Opcioni arhivski i okružni testovi koji traže
vanjsku arhivu tragova (`CITRACER_ARCHIVE_ROOT`) ili lokalnu bazu uredno se
preskaču bez vanjskih resursa (`710 passed, 8 skipped`).

## Arhitektura i mjerni ugovori

Izvorni kod CLI alata, agenata čvorova, kontrolera i modula za analizu nalazi
se u direktoriju `src/citracer`. PostgreSQL 18 C ekstenzija smještena je u
`extensions/citracer_pg`, dok se JSON i OpenAPI ugovori nalaze u direktorijima
`schemas/` i `openapi/`.

Slojevi obrade teku redoslijedom `core -> reconstruction -> trace -> analysis -> comparison`.
Agent čvora prikuplja događaje, kontroler usklađuje snimanje, a modul
`reconstruction` ostaje odvojen od granice sklapanja izlaza (`trace.document`).

Ključni mjerni ugovori koje kod i testovi provjeravaju:

- Veza između roditeljskog i podređenog operatora pripada istom planu, istoj
  naredbi i istom backendu, pa plan radnog čvora nije dijete regionalnog operatora.
- Nedostajuća mjera nikada se ne zamjenjuje nulom.
- FDW TCP bajtovi, Citus razmjena i veličina materijalizovanog repartition
  fragmenta nisu međusobno zamjenjive veličine.
- Kumulativna vremena i brojači `Temp Written Blocks` čitaju se u korijenu
  lokalnog plana i ne sabiraju se ponovo preko roditeljskih i podređenih
  čvorova stabla.

Kuka za mjerenje FDW bajtova zavisi od PostgreSQL 18 ABI ugovora i Citus 14
interfejsa. Sirovi tragovi i radni izlazi novih proba čuvaju se u ignorisanom
direktoriju `../local/`.

## Instalacija na klaster

Za instalaciju ekstenzije `citracer_pg`, agenata čvorova i kontrolera na
klaster PostgreSQL 18 i Citus 14 pogledati [`../infra/README.md`](../infra/README.md).
