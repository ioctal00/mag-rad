# Aktivna mrežna mjerenja za H1

Deset čvorova glavne instalacije, tri logička regiona i dvanaest privatnih veza. Početni panel obuhvata 24 smjera, po dva ponavljanja. Oba tretmana i završna provjera obuhvataju oba smjera GAC ↔ EU i GAC ↔ APAC. Izvor i cilj u JSON-u su živi aliasi inventara. Datumi u sirovim zapisima su UTC.

| Profil | Pošiljalac → primalac | Medijan RTT (ms) | ICMP primljeni/poslani | TCP na primaocu, raspon (Mbit/s) |
| --- | --- | ---: | ---: | ---: |
| baseline | eu-analytics-1 → apac-coord-1 | 0.496 | 32/32 | 1452.9–1693.4 |
| baseline | apac-coord-1 → eu-analytics-1 | 0.469 | 32/32 | 1397.8–1444.0 |
| baseline | apac-coord-1 → apac-worker-1 | 0.496 | 32/32 | 1338.2–1362.4 |
| baseline | apac-worker-1 → apac-coord-1 | 0.497 | 32/32 | 1891.4–1901.7 |
| baseline | apac-coord-1 → apac-worker-2 | 0.425 | 32/32 | 1336.9–1344.1 |
| baseline | apac-worker-2 → apac-coord-1 | 0.429 | 32/32 | 1454.6–1473.9 |
| baseline | apac-worker-1 → apac-worker-2 | 0.446 | 32/32 | 1871.9–1937.6 |
| baseline | apac-worker-2 → apac-worker-1 | 0.443 | 32/32 | 1233.3–1418.7 |
| baseline | eu-analytics-1 → eu-coord-1 | 0.397 | 32/32 | 1335.7–1376.1 |
| baseline | eu-coord-1 → eu-analytics-1 | 0.416 | 32/32 | 1155.9–1198.8 |
| baseline | eu-coord-1 → eu-worker-1 | 0.395 | 32/32 | 709.6–732.4 |
| baseline | eu-worker-1 → eu-coord-1 | 0.387 | 32/32 | 1212.7–1397.3 |
| baseline | eu-coord-1 → eu-worker-2 | 0.398 | 32/32 | 1013.9–1256.2 |
| baseline | eu-worker-2 → eu-coord-1 | 0.408 | 32/32 | 1480.9–1623.9 |
| baseline | eu-worker-1 → eu-worker-2 | 0.440 | 32/32 | 1393.8–1395.4 |
| baseline | eu-worker-2 → eu-worker-1 | 0.405 | 32/32 | 1483.0–1566.8 |
| baseline | eu-analytics-1 → us-coord-1 | 0.393 | 32/32 | 1614.2–1619.5 |
| baseline | us-coord-1 → eu-analytics-1 | 0.402 | 32/32 | 1554.7–1590.7 |
| baseline | us-coord-1 → us-worker-1 | 0.445 | 32/32 | 1509.3–1556.6 |
| baseline | us-worker-1 → us-coord-1 | 0.414 | 32/32 | 1474.1–1501.7 |
| baseline | us-coord-1 → us-worker-2 | 0.352 | 32/32 | 1511.5–1593.5 |
| baseline | us-worker-2 → us-coord-1 | 0.402 | 32/32 | 1384.2–1391.5 |
| baseline | us-worker-1 → us-worker-2 | 0.474 | 32/32 | 1497.0–1497.8 |
| baseline | us-worker-2 → us-worker-1 | 0.475 | 32/32 | 1143.5–1282.2 |
| delay8 | eu-analytics-1 → eu-coord-1 | 8.510 | 32/32 | 1592.1–1626.1 |
| delay8 | eu-coord-1 → eu-analytics-1 | 8.515 | 32/32 | 1251.4–1292.8 |
| delay8 | eu-analytics-1 → apac-coord-1 | 0.435 | 32/32 | 1661.3–1693.7 |
| delay8 | apac-coord-1 → eu-analytics-1 | 0.439 | 32/32 | 1165.6–1285.4 |
| variable | eu-analytics-1 → eu-coord-1 | 21.200 | 32/32 | 27.1–27.1 |
| variable | eu-coord-1 → eu-analytics-1 | 19.950 | 32/32 | 975.7–1100.9 |
| variable | eu-analytics-1 → apac-coord-1 | 0.459 | 32/32 | 1681.0–1683.7 |
| variable | apac-coord-1 → eu-analytics-1 | 0.427 | 32/32 | 1208.5–1345.5 |
| restored | eu-analytics-1 → eu-coord-1 | 0.422 | 32/32 | 1446.8–1555.4 |
| restored | eu-coord-1 → eu-analytics-1 | 0.417 | 32/32 | 992.7–1262.3 |
| restored | eu-analytics-1 → apac-coord-1 | 0.426 | 32/32 | 1620.4–1635.7 |
| restored | apac-coord-1 → eu-analytics-1 | 0.429 | 32/32 | 1248.3–1398.9 |

Privremeni egress filter na GAC-u usmjerio je probe prema EU koordinatoru na zaseban IFB. Selektori obuhvataju privatni izvor i cilj te TCP/UDP port 48371 ili ICMP paket dužine 121 bajt. Prvi profil dodaje 8 ms u jednom smjeru. Drugi dodaje 20 ms s varijacijom 4 ms prema normalnoj raspodjeli i ograničava brzinu na 30 Mbit/s. Na TCP test u povratnom smjeru utiče i odgoda potvrda. Probe imaju istu privatnu rutu kao SQL i zaseban servisni port. Filter prepoznaje IP adrese, port ili veličinu paketa. Istovremeni tuđi paket s istim selektorima mogao bi proći istom granom. SQL sesije nisu pokretane niti mjerene. Brojači u JSON-u daju priraste nakon svakog smjera. Kontrolni par dijeli GAC interfejs. Tokom njegovih mjerenja brojači svih pet selektora ostali su isti. Ukupan broj paketa na IFB-u uključuje i nekoliko malih paketa izvan tih selektora.

Svako ponavljanje sadrži 16 ICMP zahtjeva u razmaku od 65 ms. Varijacija RTT-a je uzoračka standardna devijacija, a gubitak je udio zahtjeva bez odgovora. UDP test traje dvije sekunde pri ponuđenom 1 Mbit/s i čuva iperf3 jitter i gubitke. TCP rezultat je efektivna brzina jednog dvosekundnog toka na primaocu, u decimalnim Mbit/s. Raspon prikazuje dva kratka ponavljanja i uključuje uticaj početnog rasta TCP prozora. Stvarno jednosmjerno kašnjenje nije mjereno. Polovina medijana RTT-a pretpostavlja simetriju, koja je narušena namjernim tretmanima.

Manifest sadrži rute i Git reviziju. Direktorij raw čuva naredbe, vremena, statuse i odvojene izlaze. Datoteka observations.json povezuje ponavljanja sa sirovim zapisima. Početne i završne rute te konfiguracije redova, klasa i filtera upoređene su za sve čvorove. Direktorij attempts/ping-option čuva raniji pokušaj koji je stao zbog nepodržane opcije za ping, prije prvog tretmana. U attempts/noexec-watchdog zabilježen je i pokušaj zakazivanja povratka na sistemu s noexec za /run. Filteri su postavljeni nakon uspješnog zakazivanja preko /bin/bash.

## Ponavljanje

Iz korijena repozitorija, uz provjeren pristup istom inventaru, izaberi nov izlazni direktorij. Potrebni su slobodan port 48371 i podrška za IFB, netem, iperf3, tc, iptables i systemd.

    source ~/.config/master-regimes-infra/env
    n=local/h1-konfiguracije-20261204/network
    outdir=local/h1-mrezno-ponavljanje-$(date +%Y%m%d-%H%M%S)
    python3 "$n/runner.py" "$outdir"
    python3 "$n/summarize.py" "$outdir"
