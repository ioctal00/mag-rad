# Izmjerena propusnost RAM-a i diska

Dana 4. decembra 2026. između 00:34 i 00:37 po sarajevskom vremenu izmjeren je jedan GAC te po jedan koordinator i dva workera u tri regiona. Prvo je za svaki čvor izračunat medijan ponavljanja. Sljedeća tabela sažima tih deset medijana. Za model konkretnog izvršenja koristi vrijednost odgovarajućeg čvora u [profilu](../hardware_config_measured.json) ili [CSV tabeli](per-node.csv).

| Uslov | Čitanje, medijan deset čvorova | Pisanje, medijan deset čvorova |
| --- | ---: | ---: |
| RAM, sekvencijalno, jedan vCPU | 13,10 GiB/s | 26,17 GiB/s |
| Disk, sekvencijalni blokovi od 1 MiB | 1.228,9 MiB/s | 980,7 MiB/s |
| Disk, nasumični blokovi od 8 KiB, QD1 | 46,7 MiB/s (5.982 IOPS) | 171,2 MiB/s (21.911 IOPS) |

Svi gosti izlažu najveći procesorski cache od 16 MiB. RAM proba uzastopno obrađuje prethodno popunjenih 256 MiB. Čitanje učitava i sabira svaku riječ, a pisanje koristi AVX2 streaming store instrukcije. U JSON-u su zadržani broj i trajanje svih prolaza, uključujući označeno zagrijavanje. RAM čitanje i pisanje predstavljaju različite petlje i različito korištenje procesorske memorijske hijerarhije.

Svaki diskovni test koristio je privatnu datoteku na istom `/dev/vda2` (ext4) na kojem je PGDATA. Uspjeli su direktni I/O (`O_DIRECT`), provjera sadržaja po čitanju i provjera kernelovih brojača I/O-a. Za pisanje je u svakoj seriji uključen jedan završni `fdatasync`. To opisuje seriju operacija nad virtualnim diskom uključujući moguće cacheve hipervizora i skladišne usluge. Za trošak pojedinačnog trajnog upisa, npr. WAL flush nakon svake transakcije, potrebno je drugačije mjerenje.

Očitavanja prije i poslije svake probe pokazuju nula drugih aktivnih SQL klijenata na mjerenom čvoru. OS je tokom pojedinih proba bilježio pozadinsku aktivnost swapa, od 0 do 72 učitane i od 1 do 2.526 iznesenih stranica po gostu. Ovi brojači obuhvataju sve procese gosta kroz cijelu probu. Na kraju je na svih deset čvorova potvrđen aktivan PostgreSQL i uklanjanje privremenih direktorija. [Pojedinačna mjerenja](raw) · [Završna provjera](postflight.json)

## Reprodukcija

Iz korijena monorepozitorija prva komanda ponavlja obračun iz snimljenih redova. Druga i treća rade novu živu kalibraciju u svježem odredištu uz postojeći pristup istoj instalaciji.

```bash
hw=local/h1-konfiguracije-20261204/hardware
python3 -B "$hw/io/summarize.py" "$hw/io" "$hw/hardware_config.json" "$hw/hardware_config_measured.json"

outdir="local/h1-io-$(date -u +%Y%m%dT%H%M%SZ)"
python3 -B "$hw/io/collect.py" "$outdir"
python3 -B "$hw/io/summarize.py" "$outdir" "$hw/hardware_config.json" "$outdir/hardware_config_measured.json"
```

[Protokol](PROTOKOL.md) · [Ulazi i tok mjerenja](manifest.json) · [RAM petlje](ram.c) · [Diskovni test](probe.py)
