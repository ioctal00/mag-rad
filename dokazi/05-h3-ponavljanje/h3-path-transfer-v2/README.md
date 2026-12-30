# Projekcija završnog regionalnog modela na postojeće H3 kontrole

Retrospektivno, bez fitovanja ili novog SQL-a. Originalni H3 kriterij nije promijenjen.

Stanja: 21; mjereni snimci: 105; podobne stanje-putanje: 42/42.

| Faktor | Porodica | Podobni parovi | Ista FCM oznaka | Ista K-means oznaka | TVD medijan | TVD maksimum |
|---|---|---:|---:|---:|---:|---:|
| volume | all | 12/12 | 12 | 12 | 0.02353002727021857 | 0.05695383496100248 |
| volume | h3:gac_fanin | 4/4 | 4 | 4 | 0.0003215754818299641 | 0.0005636720069860865 |
| volume | h3:regional_aggregate | 4/4 | 4 | 4 | 0.055859393370164746 | 0.05695383496100248 |
| volume | h3:repartition_join | 4/4 | 4 | 4 | 0.02353002727021857 | 0.024705685683595782 |
| delay_ms | all | 12/12 | 12 | 12 | 0.0 | 0.0013394504494104592 |
| delay_ms | h3:gac_fanin | 4/4 | 4 | 4 | 0.0 | 0.0 |
| delay_ms | h3:regional_aggregate | 4/4 | 4 | 4 | 0.0 | 0.0 |
| delay_ms | h3:repartition_join | 4/4 | 4 | 4 | 0.0 | 0.0013394504494104592 |
| eu_share | all | 12/12 | 12 | 12 | 0.017855200011704757 | 0.1272144309472269 |
| eu_share | h3:gac_fanin | 4/4 | 4 | 4 | 0.00024336839717635506 | 0.0014991999782735382 |
| eu_share | h3:regional_aggregate | 4/4 | 4 | 4 | 0.04436958579825108 | 0.1272144309472269 |
| eu_share | h3:repartition_join | 4/4 | 4 | 4 | 0.017855200011704757 | 0.058959568698647984 |

Nema praga prolaska: ovo je opis odziva, ne nova potvrda H3.
WAN vrijeme nije koordinata; nepromijenjeno članstvo ne dokazuje detekciju mreže.
Promjena regionalnog udjela nije isto što i neravnomjernost unutar worker grupe.
Izlazak iz trening raspona je opisan u summary.json, bez izmišljene OOD granice.

states.json čuva vrijednosti svih šest koordinata, članstva i razloge nepodobnosti.
comparisons.json čuva svaku uparenu promjenu; repeat-projection.json referencu ponavljanja.
path-provenance.jsonl.gz i source-index.json čuvaju pripadnost i izvorne vrijednosti.

## Reprodukcija

Iz direktorija s repozitorijima:

~~~sh
master-regimes/.venv/bin/python -B citracer/experiments/h3-path-transfer-v2/run.py --output /tmp/h3-path-transfer-replay
~~~

Odredište mora biti novo. Nema pristupa bazi. Koristi se već sačuvani protocol-lock.json.
