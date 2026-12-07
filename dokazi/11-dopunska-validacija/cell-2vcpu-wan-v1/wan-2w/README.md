# Par LAN ↔ WAN s dva workera po regionu (`eu-us-wan-2c`, 7. 12. 2026)

Kampanja ponavlja E2, E3 i E4 iz
[`cell-2vcpu-v1`](../../dokazi/11-dopunska-validacija/cell-2vcpu-v1/README.md)
na ćeliji istog oblika, ali sa stvarnim transatlantskim WAN-om prema US-u.
Ništa iz kampanje nije uneseno u rukopis.

| | `cell-2vcpu-v1` (referenca) | Ova kampanja |
| --- | --- | --- |
| Ćelija | `eu-us-gac-2c`, sve u AMS | `eu-us-wan-2c`: GAC i EU u AMS, US u EWR |
| Oblik | GAC + 2 × (1 koordinator + 2 workera), 7 × `vhf-2c-2gb` | isto |
| GAC ↔ US | AMS VPC, ~0,4 ms | javni WAN kroz WireGuard, 74,5 ms prije i 78,4 ms poslije kampanje |
| PostgreSQL | 18.4 | 18.7 |
| Podaci | 1M događaja, 32 sharda, 16/16 | isti CSV (bajt-identičan), 16/16 |
| FDW `fetch_size` | 1000 | 1000 (u W1 namjerno variran) |

**Priprema ćelije.** Treći worker svakog regiona je prvo uklonjen iz Citusa
(`citus_remove_node`), nakon brisanja tabela kampanje
`wan-replikacija-eu-us-wan-2c-20261207`. Zatim su oba servera ugašena kroz
Terraform (`make cell-plan SCALE_DOWN=1`, vidi
[configs/cells/README.md](../../infra/configs/cells/README.md#smanjenje-broja-workera)).
WireGuard i kontroler Citracera ponovo su postavljeni za 7 čvorova, a
`verify-citus` je prošao. Skup od 1M događaja potom je ponovo učitan
([datasets.json](datasets.json)).

Protokol je u [protocol.json](protocol.json) i zamrznut je prije prvog
mjerenog izvršenja. Jedina ispravka (očekivani broj redova, vidi
„Odstupanja“) unesena je prije ijednog mjerenog izvršenja.

## Ukupni ishod

Prihvaćeno je svih 39 koraka: 24 mjerena traga, 7 praćenih zagrijavanja,
13 `idle` izvršenja (jedno je zagrijavanje) i kontrolni prozor. Svaki trag je `valid`, `complete`, s
`issue_count=0` i bez gubitaka u transportu, a svih 31 makro profila ima
ispravno vremensko razlaganje. Nakon kampanje FDW serveri su vraćeni na
`fetch_size=1000`. Nijedan čvor nema netem qdisc ni nftables tabelu, a
ekstenzija je ista kao prije kampanje.

| Blok | LAN (`cell-2vcpu-v1`) | Stvarni WAN (ova kampanja) |
| --- | --- | --- |
| **W1 / E2**: GAC join, `fetch_size` 1000 | 1.556,3 ms | **18.020,1 ms** (+16,5 s) |
| **W1 / E2**: regional pushdown | 351,6 ms | **459,3 ms** (+108 ms) |
| **W1 / E2**: ubrzanje pushdowna | 4,43× | **39,2×** (pri `fetch_size` 5000: 11,7×; pri 500: 69,7×) |
| **W1 / E2**: temp blokovi na GAC-u (GAC join) | 4.170 | 4.170–4.171 |
| **W2 / E3**: kolocirano → repartition | 145,1 → 8.671,4 ms (59,8×), EU | 256,2 → 6.212,5 ms (**24,3×**), US preko WAN-a |
| **W2 / E3**: FDW izlaz / preraspodjela $D_{rep}$ | 838 B / 31.969.228 B | **838 B / 31.969.228 B** (identično) |
| **W2 / E3**: $h_s$ | 94,19% | **93,89%** |
| **W3 / E4**: režijski trošak, medijan | +7,47% (~166 ms) | **+0,32%** (~100 ms), 95% bootstrap −0,23% do +2,49% |

## W1. E2 i broj dohvata preko WAN-a

Isti SQL kao E2 (`capture_executor_segments=on`). Prije svakog izvršenja
`fetch_size` je postavljen na oba FDW servera. U svakom stanju je $K_f$
tačno onaj planirani (31 / 147 / 292 / 1), a svi rezultati imaju isti hash.

| Stanje | $K_{f,\mathrm{US}}$ | Bajtovi US | GAC (medijan) | `t_ost,US` | `t_ost,EU` | `t_ost,US` / GAC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `gac_join`, fs 5000 | 31 | 4.637.833 | 5.364,4 ms | 4.099,2 ms | 181,8 ms | 0,76 |
| `gac_join`, fs 1000 | 147 | 4.651.739 | 18.020,1 ms | 16.612,5 ms | 225,9 ms | 0,92 |
| `gac_join`, fs 500 | 292 | 4.667.704 | 32.025,6 ms | 30.656,5 ms | 299,5 ms | 0,96 |
| `pushdown` | 1 | 792 | 459,3 ms | 153,1 ms | 7,7 ms | 0,33 |

- **Ubrzanje pushdowna raste s brojem dohvata.** Na LAN-u je 4,43×, a
  preko WAN-a 11,7× do 69,7×, zavisno od `fetch_size`. Pri istoj postavci
  kao na LAN-u (1000) iznosi 39,2×. GAC join je skuplji za 16,5 s, a
  pushdown samo za 108 ms (oko 1,4 RTT-a).
- **Linearnost.** Za svih 12 izvršenja vrijedi
  `t_ost,US = 609,5 + 102,85 · K_f` ms, uz $R^2 = 0{,}997$. Pri gotovo
  jednakoj količini podataka (4,64–4,67 MB) svaki dodatni dohvat košta
  107,9 ms (1,41 RTT-a) između `fetch_size` 5000 i 1000, odnosno 96,9 ms
  (1,27 RTT-a) između 1000 i 500. RTT je ovdje srednja vrijednost mjerenja
  prije i poslije kampanje (76,4 ms).
- **Više od jednog RTT-a po dohvatu.** U prethodnoj kampanji (logistička
  shema, prosti `MATERIALIZED` CTE) dodatni dohvat pri istim bajtovima koštao
  je 0,97 RTT-a. Ovdje je to 1,27–1,41 RTT-a. Razlika je vjerovatno rad
  GAC-a između dohvata unutar `t_ost` (materijalizacija CTE-a u temp,
  4.170 blokova), ali to nije posebno razloženo.
- **Lokalna EU grana u istom tragu** ostaje na 8–300 ms i raste samo s
  brojem EU dohvata (~0,45 ms po dohvatu). Kontrast EU ↔ US u jednom tragu je
  prirodan i ne traži `tc netem`.
- **Isti posao na GAC-u.** GAC join piše 4.170 temp blokova, isto kao na
  LAN-u. Razlika u trajanju je dakle čekanje na mrežu, a ne drugačiji rad.

**`TCP_INFO` naspram nftables na `wg0`.** Brojanje je isto kao u B2 prethodne
kampanje, a brojač je radio tokom svih 16 izvršenja W1.

- **Kontrasti po $K_f$ unutar istog SQL oblika poklapaju se do bajta.** Za
  `gac_join` fs 500 − fs 5000 obje mjere daju 29.871 B.
- **Konstantna razlika zavisi od oblika upita, a ne od $K_f$.** Iznosi
  4.124 B za `gac_join` (dva FDW skeniranja po regionu: events i users) i
  4.078 B za `pushdown` (jedno skeniranje). Zato se kontrasti `gac_join` −
  `pushdown` razlikuju za konstantnih 46 B, što je relativna greška od
  najviše 5,4 · 10⁻⁵.
- **Jedan izuzetak:** izvršenje `gac_join` fs 500 r1 ima 205 B više samo na
  nftables strani (4.329 umjesto 4.124). To odgovara ponovno poslanom TCP
  segmentu, koji nftables broji, a `TCP_INFO` ne, ali nije provjereno.
- **Sav promet ide kroz tunel:** nijedan paket nije stigao mimo `wg0`.
- **Prazan kontrolni prozor** izbrojao je 0 B.

## W2. E3 (H4) na US regionu, preko WAN-a

Isti SQL kao E3, ali nad `fdw_us` i za prvih 25 tenanata US regiona
(`tenant_id BETWEEN 101 AND 125`, umjesto `<= 25` na EU).

| Stanje | GAC (medijan) | FDW izlaz | `t_ost,US` (WAN čekanje) | `t_reg,US` | $D_{rep}$ | $h_s$ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| kolocirano | 256,2 ms | 838 B, 11 redova | 161,0 ms | 94,6 ms | 0 | — |
| repartition | 6.212,5 ms | 838 B, 11 redova | 167,9 ms | 6.044,1 ms | 31.969.228 B | 93,89% (93,88–93,92%) |

- **H4 obrazac se održava i preko stvarnog WAN-a.** Oba stanja vraćaju isti
  rezultat i isti FDW izlaz od 838 B. Preraspodjela unutar regiona je
  38.149× veća od tog izlaza, a pripremni podplan nosi 93,9% regionalnog
  vremena. WAN čekanje je ~2 RTT-a u oba stanja i čini samo 2,7% trajanja
  repartition varijante.
- **FDW izlaz i $D_{rep}$ su bajt-identični LAN-u, iako je region drugi.**
  Generator za tenante 101–125 daje iste veličine kao za 1–25.
- **Omjer 24,3× nije direktno uporediv s LAN-ovih 59,8×.** Kolocirana
  varijanta je sporija za ~110 ms WAN čekanja, a regionalni rad repartition
  varijante brži je nego na LAN-u (6,0 s naspram 8,7 s). Taj rad se izvodi na
  drugim hostovima (US workeri ove ćelije su u CPU benchmarku
  [h1-konfiguracije-eu-us-wan-2c-20261207](../h1-konfiguracije-eu-us-wan-2c-20261207/hardware/cpu/README.md)
  najbrži, ~3.160–3.210 ev/s) i na PostgreSQL-u 18.7. Uzrok razlike nije
  posebno izmjeren.

## W3. E4 režijski trošak (ABBA, 6 blokova)

Isti SQL kao E4 (`mod(tenant_id, 2) = 0`, 250.000 događaja po regionu,
$K_{f,\mathrm{US}}=251$). Isti su i krakovi: `idle` kao psql na GAC-u uz
`work_mem=4MB`, a `full` kao izvršenje kroz kontroler bez dodatnih postavki.

| Blok | Redoslijed | idle ms | full ms | Režija |
| ---: | --- | ---: | ---: | ---: |
| 1 | idle prvi | 29.860,0 | 29.721,1 | −0,47% |
| 2 | full prvi | 29.606,1 | 29.610,1 | +0,01% |
| 3 | idle prvi | 29.565,4 | 30.607,2 | +3,52% |
| 4 | full prvi | 31.042,9 | 31.102,7 | +0,19% |
| 5 | idle prvi | 31.118,9 | 31.574,5 | +1,46% |
| 6 | full prvi | 31.069,7 | 31.210,1 | +0,45% |

Medijan je **+0,32%** (95% bootstrap interval −0,23% do +2,49%, 10.000
uzoraka po blokovima), a medijan apsolutne razlike je 100,1 ms. Na LAN-u je
isti par dao +7,47%, odnosno ~166 ms.

- **Apsolutni trošak ostaje istog reda veličine** (~0,1–0,2 s), ali se dijeli
  s 30 s umjesto s 2,5 s trajanja, pa relativni trošak gotovo nestaje.
- **Pomak osnovice tokom kampanje.** Osnovica je od bloka 4 porasla za
  ~1,5 s, u oba kraka. RTT je tokom kampanje porastao sa 74,5 na 78,4 ms, a
  251 serijski dohvat to umnožava. ABBA uparivanje po blokovima ovaj pomak
  poništava.
- **Isto ograničenje kao na LAN-u:** `idle` mjeri od pokretanja psql procesa,
  a `full` mjeri `execution.duration_ms`.

## Odstupanja i ograničenja

1. **Očekivani broj redova bio je pogrešan u prvoj verziji protokola.**
   Pisalo je 22 za E2 i 16 za E4, a tačno je 11 i 8. Provjera je zaustavila
   prvo zagrijavanje (`W1-gac_join_fs5000-w`, zapisano kao `failed` u
   `records.jsonl`). Ispravka je unesena u `protocol.json` prije ijednog
   mjerenog izvršenja, a zagrijavanje je ponovljeno.
2. **W2 je izvršen na US regionu**, s drugim tenantima i drugim generisanim
   redovima. Veličine (FDW izlaz, $D_{rep}$, broj redova) su ipak identične.
3. **U W1 je `fetch_size` mijenjan na oba servera**, pa se uz US mijenja i
   $K_{f,\mathrm{EU}}$. Direktan par s LAN-om je samo stanje 1000.
4. **Hardver, verzija i RTT.** PostgreSQL je 18.7 naspram 18.4, hostovi su
   drugačiji, a RTT se tokom kampanje kretao od 74,5 do 78,4 ms.

## Reprodukcija

Iz korijena monorepozitorija, dok je ćelija podignuta s dva workera po regionu:

```sh
python3 -B local/wan-2w-eu-us-wan-2c-20261207/prepare.py   # preflight, 1M skup, 16/16, FDW provjere
python3 -B local/wan-2w-eu-us-wan-2c-20261207/run.py       # W1-W3 (preskače prihvaćene korake)
cd local/wan-2w-eu-us-wan-2c-20261207
node analyze.mjs && python3 -B summarize.py                # runs-branches.json, results.json
sha256sum -c SHA256SUMS
```
