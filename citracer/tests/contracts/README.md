# Ugovorni uzorci prenosivosti

Ovi testni uzorci fiksiraju vanjske oblike podataka koje Citracer prima na ulazu. Namjerno su svedeni na male isječke stvarnih snimaka, a ne na sintetičke primjere niti na zamjenske potpune dokumente traga.

| Uzorak | Izvorni snimak (arhiviran) | Fiksirani ugovor |
| --- | --- | --- |
| [`gac-postgres-fdw-plan.json`](gac-postgres-fdw-plan.json) | `examples/traces/readiness/join-before-pushdown.json` | PostgreSQL `Foreign Scan`, `Remote SQL` i Citracerova obilježja grana i kursora |
| [`gac-postgres-fdw-four-region-plan.json`](gac-postgres-fdw-four-region-plan.json) | arhivirani snimak skaliranja topologije `R4/W2/S32` | Četiri identiteta FDW regiona izvedena iz topologije, uključujući `latam` bez tvrdo kodiranih imena |
| [`regional-citus-repartition-plan.json`](regional-citus-repartition-plan.json) | `examples/traces/readiness/apac-repartition-join.json` | Citus Adaptive `Custom Scan`, brojevi distribuiranih poslova i zadataka, zavisni poslovi mapiranja i spajanja te tekstualni opis obima torki |
| [`worker-postgres-plan.json`](worker-postgres-plan.json) | `examples/traces/readiness/join-after-pushdown.json` | Standardna polja operatora na PostgreSQL workeru i identitet relacije sharda |
| [`citus-repartition-sql.json`](citus-repartition-sql.json) | arhivirani oblici događaja kuke u Citusu 14 pokriveni u [`tests/test_intermediate_results.py`](../test_intermediate_results.py) | prefiks proizvođača, grupisani identifikatori rezultata i krajnje tačke pri preuzimanju te identifikatori rezultata potrošača |

JSON uzorci planova zadržavaju tačne nazive polja i reprezentativne vrijednosti zabilježene u navedenim snimcima. Svedeni su na najmanji cjelovit objekat plana potreban za ugovor raščlanjivača kako testni skup ne bi udvostručavao velike datoteke tragova.

Datoteka [`tcp_info_layout_probe.c`](tcp_info_layout_probe.c) kompajlira se i izvršava u sklopu ugovornih testova na Linuxu. Pri prevođenju provjerava da zaglavlje sadrži brojače bajtova, a pri izvršavanju ispisuje i provjerava odnos operatora `sizeof` i `offsetof`. Ponašanje poziva `getsockopt(TCP_INFO)` na stvarnom klasteru pokriveno je zasebnom mjernom kampanjom.


## Opis historijskog ogleda

[Opis 30 izvršenja](mechanism-diff-panel-v1.json) čuva očekivana obilježja
tragova. Test `test_every_edge_suite_execution_declares_trace_expectations`
provjerava da su navedena za svako izvršenje. Putanje SQL datoteka odnose
se na tadašnje radno okruženje. Test čita samo opis ogleda i ne šalje upite
bazi.

Datoteka je prenesena bez izmjena iz `experiments/mechanism-diff-panel-v1/panel.json`
u istom izdanju Citracera kao [referentni snimci](../../../provenance/archived-traces.json).
Izvorni commit je `2ef42d7286351af4eccff220066e06deb5348dbc`, a SHA-256
datoteke je `f1d57c939671b0b80a6d61494c48c19a8ce85b367106a3d6c461496e163bb1bd`.
