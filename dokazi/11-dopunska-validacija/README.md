# Dopunska validacija: četverorežimski režijski trošak, trajna materijalizacija i pokazatelji prijave (`dokazi/11-dopunska-validacija/`)

Ovaj paket sadrži rezultate, SQL upite i skripte za provjeru bez pristupa
klasteru. [Pregled po tabelama](../../provenance/README-paket-provjere.md)
povezuje rezultate s važećom verzijom rada.

## Dvije osnovice za trošak snimanja

U [ogledu za Tabelu 5](trosak-snimanja-v1/README.md) ekstenzija je učitana u
oba izvršenja para. Za svaki par računa se koliko je duže trajao upit sa
snimanjem, a zatim se uzima medijan tih razlika.

U [zasebnom ogledu na deset servera](live-validacija/README.md) osnovica je
PostgreSQL bez Citracera (`vanilla`). Poređenjem medijana po 12 izvršenja sa
snimanjem (`full`) i bez Citracera dobija se **12,9%** za veliki FDW tok i
**11,0%** za obradu na GAC-u. U istom ogledu postoje i uparena poređenja
sa učitanom, neaktivnom ekstenzijom (`idle`). Njihovi su rezultati
**12,17%** i **11,58%** za ista dva upita.

## Sadržaj

1. **[`offline-prijava/`](offline-prijava/README.md)** — potpuno offline izračun
   razlikujuće važnosti pokazatelja $I_{j,m} = |\mu_{j,m} - \bar{x}_m| / s_m$
   (prijava teme, Odj. 1.8) i unutrašnjih indeksa valjanosti klastera
   (Silhouette, FPC, PE, Xie–Beni) nad zaključanim 8D modelima iz
   `dokazi/06-reprezentacije-v1/` i `evaluacija/podaci/` (46/46 kontrola
   vjernosti bez ponovnog učenja). Tumačenje grupa i ocjena doprinosa
   pokazatelja za RQ4 nalaze se u poglavljima 9 i 10.
2. **[`live-validacija/`](live-validacija/README.md)** — sažeci, po-izvršenju
   CSV/JSON tabele i SQL upiti sa živog desetočvornog klastera (PostgreSQL 18.4,
   Citus 14.0.1, `citracer_pg` 0.10.0):
   - [`e1-materijalizacija/`](live-validacija/e1-materijalizacija/): 72 Citracer
     traga za studiju trajne materijalizacije (`Q1` FDW fan-in i `Q2` regionalna
     predagregacija pri 0 i 60 ms WAN kašnjenja) iz Odjeljka 10.2, uz
     pune SQL definicije u [`sql/`](live-validacija/sql/).
   - [`e2-cetverorezimski-trosak/`](live-validacija/e2-cetverorezimski-trosak/):
     120 SQL izvršenja u 6 naizmjeničnih faza kroz 4 režima (`vanilla`, `idle`,
     lokalni `auto_explain` na GAC-u i puni Citracer) bez regionalnog
     zapisivanja planova, uz zasebnu provjeru s četiri klijenta alata `pgbench`.
     Od ukupno 120 izvršenja, 24 služe za zagrijavanje.
   - **[`trosak-snimanja-v1/`](trosak-snimanja-v1/README.md)** donosi mjerenja
     za četiri upita u tri uslova, ukupno 192 mjerena izvršenja uz dopunske
     parove za upite 3 i 4. Oba ogleda troška opisana su u Odjeljku 6.2.2.
3. **[`offline-osjetljivost/`](offline-osjetljivost/provjeri_osjetljivost.py)** —
   reproducibilne offline kontrole osjetljivosti nad zaključanim dokazima
   (H4 pri pragu 16 KiB i regionalni $\mathrm{ISF}_{\mathrm{EU}}$, porodični
   bootstrap intervali i `median/IQR` kontrola za 11D u H1, 7D ablacija
   kolinearne koordinate $T_{w,\max}/W$ za H1 i H2, FCM osjetljivost za
   $m \in \{1{,}5;\ 2{,}0;\ 2{,}5;\ 3{,}0\}$ uz neizrazito ponderisane
   semantičke profile $q_k^{\mathrm{fuzzy}}$, medijanski MAE i direktnu
   rekonstrukciju naučenih centara $v_k$, bazna linija direktnog očitavanja
   pravilima bez grupisanja, provjera nekolabiranja na 8 mješovitih blokova,
   te četveroslojna lokalna stabilnost s relativnim udjelom rada `base_share` u H3).
4. **[`citracer-popravke-v1/`](citracer-popravke-v1/README.md)** — verifikacija
   uživo nakon otklanjanja popravljivih ograničenja Citracera (TCP pripisivanje
   kod `ReScanForeignScan`, jednosesijsko spajanje ponovljenih FDW kursora za
   `Q2`, lijeni strop od 65.536 finih izvršnih segmenata za `fdw_large`,
   usklađeni podrazumijevani strop od 16.384 događaja i spool datoteka, te
   netrasirane PostgreSQL kontrole za `Q17`, `Q20` i `Q21` uz `citracer.enabled = off`).
5. **[`citracer-popravke-v2/`](citracer-popravke-v2/README.md)** — verifikacija
   uživo na ćeliji `eu-us-gac-2c` (PostgreSQL 18.7) za nezaokružene brojače
   `ntuples`/`nfiltered1` preko `explain_per_node_hook` (1.000-petljasta sonda)
   i razdvajanje stvarno dohvaćenih FDW redova (`fetched_rows`) od lokalnog
   ponavljanja bafera (`local_rescan_count`, 20-petljasta FDW sonda).
6. **[`cell-2vcpu-v1/`](cell-2vcpu-v1/README.md)** — ciljana hardverska provjera
   na izolovanoj sedmočvornoj dvojezgrenoj ćeliji (`eu-us-gac-2c`, 2 vCPU, 2 GiB RAM,
   EU+US+GAC, milion događaja, `max_parallel_workers_per_gather = 2`, 33 potpuna traga):
   lokalni `Gather Merge` paralelizam i realni spill pri `work_mem = 1 MB` bez
   višestrukog brojanja, kvalitativna potvrda tekućeg primjera i H4 skrivenog
   `repartition` rada ($h_s = 94{,}2\%$), izolovani i konkurentni upareni režijski
   trošak u 6 ABBA blokova te izolacija praćenja tokom 29.759 konkurentnih EU
   `pgbench` upita. U historijskom [sažetku](cell-2vcpu-v1/rezultati.json)
   oznaka `vanilla` uz poredbenu vrijednost 12,17% za jedno jezgro je pogrešna.
   [Izvorni obračun](live-validacija/e2-cetverorezimski-trosak/sazetak.json)
   za `fdw_flow` tu koristi `idle` kao osnovicu.
7. **[`cell-2vcpu-wan-v1/`](cell-2vcpu-wan-v1/README.md)** — ciljana replikacija
   na stvarnoj transatlantskoj federaciji (`eu-us-wan-2c`, Amsterdam `ams` ↔ New
   Jersey `ewr`, WireGuard RTT `74,5–78,4 ms`, PostgreSQL `18.7`, 2 vCPU) u dvije
   konfiguracije: 1:1 par LAN↔WAN sa 7 čvorova (`wan-2w/`, 24 mjerena traga) i
   dodatna provjera logističkih upita i H4 na devet servera (`wan-3w/`,
   tri radna čvora po regionu). Ispitani su FDW čekanje pri promjeni broja
   dohvata, slaganje brojača `TCP_INFO` i `nftables`, regionalna razmjena i
   trošak snimanja preko stvarne transatlantske veze.
8. **[`validacija-tacnosti-probe/`](validacija-tacnosti-probe/README.md)** —
   tabele proba tačnosti na desetočvornom klasteru za Odjeljak 6.2 i
   Tabelu 6. Obuhvaćeni su poređenje lokalizacije *disk spill* blokova sa statistikom
   `pg_stat_database` i zapisnikom privremenih datoteka (`l1-nodes.csv`,
   `l1-operators.csv`), izolacija istovremenih nepraćenih sesija s identičnim
   SQL tekstom (`l2.csv`, `l2-worker-times.csv`) i provjera označavanja
   nepotpunosti traga pri ograničenju broja događaja (`l3.csv`, granica 31/32).

## Offline provjera integriteta i brojeva

```sh
(cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
python3 dokazi/11-dopunska-validacija/offline-prijava/izracunaj.py
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 dokazi/11-dopunska-validacija/offline-osjetljivost/provjeri_osjetljivost.py
```
