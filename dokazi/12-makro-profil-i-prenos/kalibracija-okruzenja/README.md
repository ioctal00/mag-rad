# Kalibracija hardvera i mreže osnovnog klastera (10 čvorova, 24 smjera i `tc netem`)

Ovaj direktorij čuva izvorne sažetke kalibracije osnovnog desetočvornog klastera iz Poglavlja 6 magistarskog rada (Slika 20 i §6.1).

## Datoteke

| Datoteka | Sadržaj |
| --- | --- |
| [`hardware-per-node.csv`](hardware-per-node.csv) | Izmjerena propusnost RAM-a i diska (`O_DIRECT`) za svih 10 čvorova osnovnog klastera (`RAM read` 13,10 GiB/s, `RAM write` 26,17 GiB/s, sekvencijalni disk 1.228,9 / 980,7 MiB/s, nasumični 8 KiB disk 46,7 / 171,2 MiB/s). |
| [`hardware-README.md`](hardware-README.md) | Protokol i sažetak hardverske kalibracije deset čvorova. |
| [`network_config.json`](network_config.json) | Aktivna mrežna mjerenja za svih 24 usmjerena para osnovne mreže (`RTT < 0,5 ms`, `0%` gubitka) te asimetrične jednoregionalne `tc netem` probe na GAC izlazu (`delay8`: +8 ms samo prema EU -> RTT `8,51 ms` naspram kontrolnog APAC `0,44 ms`; `variable`: +20 ms, `30 Mbit/s` samo prema EU -> RTT `21,20 ms`, `27,1 Mbit/s`; `restored`: povratak EU na `0,42 ms`). |
| [`network-README.md`](network-README.md) | Pregled svih 24 osnovnih smjerova, `delay8`, `variable` i `restored` mjerenja te opis egress selektora. |
