# Reprezentativni SQL upiti

Ovdje su puni upiti za primjere iz poglavlja 5 i 7 te Priloga B. [Glavni katalog SQL upita](../KATALOG-UPITA.md) povezuje brojeve ispisa u radu s datotekama za svaki primjer.

| Ključ upita | Datoteka | Primjer iz rada |
| --- | --- | --- |
| `sql:izvjestaj-11-polazni` | [01-izvjestaj-11-redova-polazni.sql](01-izvjestaj-11-redova-polazni.sql) | GAC spaja pojedinačne redove i grupiše ih po segmentu i statusu korisnika. |
| `sql:izvjestaj-11-spusteni` | [02-izvjestaj-11-redova-spusteni.sql](02-izvjestaj-11-redova-spusteni.sql) | Regioni EU i US šalju po 11 redova. GAC sabira parcijalne agregate za svaku grupu. |
| `sql:h4-par1-nekolocirano` | [03-skriveni-rad-par1-nekolocirano.sql](03-skriveni-rad-par1-nekolocirano.sql) | GAC čita regionalni pogled s nekolociranim spajanjem. Zamjenom pogleda kolociranim nestaje razmjena među radnim čvorovima, a FDW priliv ostaje isti. |
| `sql:h1-raspored-worker-1` | [04-h1-raspored-worker-1.sql](04-h1-raspored-worker-1.sql) | Različiti rasponi ključa `user_id` po organizaciji utiču na raspodjelu redova među radnim čvorovima. |
