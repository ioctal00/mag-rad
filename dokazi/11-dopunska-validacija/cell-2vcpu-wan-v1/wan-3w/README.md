# Ciljana replikacija na stvarnom WAN-u (`eu-us-wan-2c`, 7. 12. 2026)

Kampanja provjerava da li nalazi o instrumentu i WAN prenosu, dobijeni uz
`tc netem` emulaciju, vrijede i na stvarnoj transatlantskoj vezi. Ovo nije
ponavljanje korpusa `O1` i ništa iz kampanje nije uneseno u rukopis.

- **Ćelija:** GAC i EU u Amsterdamu (`ams`), US u New Jerseyju (`ewr`), po
  1 koordinator i 3 workera po regionu, 9 × `vhf-2c-2gb` (2 vCPU, 2 GB),
  PostgreSQL 18.7 (glavni klaster ima 18.4), Citus 14.0-1. Konfiguracija
  ćelije je opisana u paketu
  [h1-konfiguracije-eu-us-wan-2c-20261207](../h1-konfiguracije-eu-us-wan-2c-20261207/README.md).
- **Putanja GAC → US:** javni WAN unutar WireGuard tunela (`wg0`), s privatnim
  adresama. RTT prema `us-coord-1` je 78,45 ms prije kampanje i 76,29 ms
  poslije nje (srednja vrijednost 77,37 ms), a prema `eu-coord-1` 0,38–0,43 ms.
- **Podaci:** logistička shema `freight_v1` s istim parametrom kao netem panel
  (`n=125000`, 62.500 pošiljki po regionu) i sintetički skup od 1 milion
  događaja (500.000 po regionu). CSV fajlovi tog skupa su bajt-identični onima
  iz `cell-2vcpu-v1` ([datasets.json](datasets.json)).
- **Protokol:** [protocol.json](protocol.json) je zamrznut prije prvog mjerenog
  izvršenja. Dopuna za blok B je u
  [protocol-amendment-b2.json](protocol-amendment-b2.json) (vidi „Odstupanja“).

## Ukupni ishod

Svih 49 koraka osnovne kampanje i 13 koraka dopune B2 je prihvaćeno, bez
ijednog neuspjelog pokušaja. Svaki mjereni trag je `valid`, `complete`, s
`issue_count=0` i bez gubitaka u transportu. Svih 53 makro profila ima
ispravno vremensko razlaganje (`time_valid`). Na kraju nijedan čvor nema netem
qdisc ni ostavljenu nftables tabelu, a `citracer_pg.so` je isti kao prije
kampanje.

| Blok | Pitanje | Predviđanje | Ishod |
| --- | --- | --- | --- |
| A | Raste li `t_ost,US` linearno s brojem FDW dohvata $K_f$? | $R^2 \ge 0{,}98$, nagib $\ge$ 74 ms | **Potvrđeno, uz preciziranje:** $R^2 = 0{,}989$ i nagib 94,1 ms (1,22 RTT). Cijena dohvata zavisi od veličine paketa redova. |
| A | Ostaje li lokalna EU grana mala? | `t_ost,EU` < 0,1 s | Potvrđeno, ali tijesno: najviše 98,7 ms. |
| B | Je li `TCP_INFO` tačan preko WAN-a? | razlika long − short unutar 0,1% | **Nije odgovoreno** zbog greške u dizajnu (oba kraka $K_f=1$). |
| B2 | Isto pitanje, s ispravljenim krakovima | razlika unutar 0,1% | **Potvrđeno: odstupanje je 0 bajtova.** |
| C | Važi li H4 na stvarnom WAN-u s 3 × 2 vCPU? | isti rezultat i FDW bajtovi, repartition mnogo sporiji | Potvrđeno: 44,9× sporije uz isti FDW priliv od 838 B. |
| D | Koliki je režijski trošak punog snimanja? | primarni ishod: medijan po blokovima | +0,43% (95% bootstrap: 0,17–1,56%), ~35 ms |

Rezultati po izvršenju su u [results.json](results.json), makro profili po
granama u [runs-branches.json](runs-branches.json), a dnevnici u
[run.log](run.log) i [run-b2.log](run-b2.log).

## A. Stvarni WAN i broj dohvata $K_f$

Svi upiti spajaju EU i US granu na GAC-u (`WITH ... AS MATERIALIZED`, pa
agregat nije prebačen na udaljeni čvor). U istom izvršenju EU grana služi kao
lokalna kontrola. Svaka varijanta ima 3 mjerena ponavljanja. Raspon po
varijanti je ispod 0,3% za `t_ost,US`.

| Varijanta | $K_{f,\mathrm{US}}$ | Bajtovi US | Bajtovi po dohvatu | `t_ost,US` (medijan) | `t_ost,EU` | Trajanje |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `q01_partial` | 1 | 2.326 | 2.326 | 159,9 ms | 5,9 ms | 1,30 s |
| `q03_partial` | 1 | 751 | 751 | 160,4 ms | 7,4 ms | 1,34 s |
| `q03_detail` | 48 | 847.402 | 17.654 | 5.291,8 ms | 51,2 ms | 6,55 s |
| `q01_detail` | 63 | 1.349.655 | 21.423 | 6.996,4 ms | 65,5 ms | 8,28 s |
| `q01_detail_fs500` | 126 | 1.355.261 | 10.756 | 11.723,2 ms | 97,5 ms | 13,04 s |

**Zajednička regresija** za 15 izvršenja daje
`t_ost,US = 369,3 + 94,09 · K_f` ms uz $R^2 = 0{,}98866$. Oba unaprijed
zadata kriterija su ispunjena. Ipak, jedan pravac ne opisuje dobro sve
varijante, jer cijena dohvata zavisi od količine podataka u njemu:

| Poređenje | Cijena dodatnog dohvata | U jedinicama RTT-a |
| --- | ---: | ---: |
| `q01_partial` → `q03_detail` (~17,7 KB po dohvatu) | 109,2 ms | 1,41 |
| `q01_partial` → `q01_detail` (~21,4 KB po dohvatu) | 110,3 ms | 1,43 |
| `q01_partial` → `q01_detail_fs500` (~10,8 KB po dohvatu) | 92,5 ms | 1,20 |
| `q01_detail` → `q01_detail_fs500` (isti bajtovi, +63 dohvata) | 75,0 ms | **0,97** |

- **Svaki dodatni dohvat košta tačno jedan RTT.** Kad je ukupna količina
  podataka ista, a broj dohvata se udvostruči, svaki dodatni dohvat košta
  75,0 ms, odnosno 0,97 izmjerenog RTT-a. Taj dio je čista latencija i ne
  zavisi od emulacije.
- **Veći paketi redova dodaju vrijeme prenosa.** Paket od ~21 KB košta oko
  1,4 RTT-a, a paket od ~11 KB oko 1,2 RTT-a. Dio iznad jednog RTT-a raste s
  količinom podataka po dohvatu. Zato presjek zajedničke regresije (369 ms)
  nije fizička konstanta. On nastaje miješanjem dviju veličina paketa.
- **Poređenje s netem panelom.** Uz dodatnih +60 ms na obje grane,
  `q01_detail` je u netem panelu
  (`dokazi/12-makro-profil-i-prenos/h3-wan-prenos/runs-profile.csv`) rastao za
  84,7 ms po dohvatu, tj. 1,41 × dodato kašnjenje. Na stvarnom WAN-u isti tip
  dohvata (`fetch_size` 1000, ~21 KB) košta 1,43 × izmjereni RTT. Omjer je
  praktično isti, pa se ponašanje iz emulacije ne čini njenim artefaktom.
- **Lokalna grana.** `t_ost,EU` raste za ~0,74 ms po EU dohvatu i dostiže
  najviše 98,7 ms (`fs500`, $K_{f,\mathrm{EU}}=126$). Prag od 0,1 s je
  ispunjen samo tijesno. To je posljedica broja dohvata, a ne WAN-a.
- **Nepotvrđena hipoteza.** Tokom pilota je postavljena hipoteza da dio iznad
  jednog RTT-a nastaje zato što TCP nakon pauze ponovo kreće sporim startom
  (`tcp_slow_start_after_idle=1`). Kampanja to nije testirala: postavka nije
  mijenjana, a pauze između dohvata su vjerovatno kraće od RTO-a. Uzrok dijela
  iznad jednog RTT-a ostaje otvoren.

## B i B2. `TCP_INFO` naspram nezavisnog nftables brojača

Referenca je nftables brojač na GAC-u, na unutrašnjem interfejsu `wg0`
(`ip saddr` = privatna adresa `us-coord-1`, `tcp sport 5432`). Korisni teret
se računa kao `bytes − packets · (20 + 32)`, a TCP segmenti s `doff ≠ 8`
broje se posebno.

**B (osnovni dizajn, neupotrebljiv za glavno pitanje).** Krak `long` bio je
`SELECT k, sum(v) FROM wanrep_us.q01_detail GROUP BY k`. Agregat nad jednom
stranom tabelom postgres_fdw gura na udaljeni čvor, pa su oba kraka imala
$K_f=1$ i iste bajtove (`TCP_INFO` 2.328 B, nft 6.406 B u svih 6 izvršenja).
Kontrast long − short zato iznosi 0/0. Runner je provjeravao $K_f$ samo za
blok A, pa greška nije zaustavila kampanju. Zapisi su ostavljeni u
`records.jsonl` takvi kakvi jesu.

**B2 (dopuna, zamrznuta prije pokretanja).** FDW skeniranje je umotano u
`MATERIALIZED` CTE, isto kao u bloku A. Dodat je i treći nivo $K_f$
(`fs500`), a $K_f$ se sada provjerava za svaki krak. Sva tri kraka vraćaju
isti rezultat od 91 reda (isti hash kao u bloku B).

| Krak | $K_{f,\mathrm{US}}$ | `TCP_INFO` B | nft korisni teret B | Razlika |
| --- | ---: | ---: | ---: | ---: |
| `short` | 1 | 2.326 | 6.404 | 4.078 |
| `long` | 63 | 1.349.655 | 1.353.733 | 4.078 |
| `long500` | 126 | 1.355.261 | 1.359.339 | 4.078 |

- **Kontrasti se poklapaju do bajta.** Za `long − short` obje mjere daju
  1.347.329 B, a za `long500 − short` 1.352.935 B. To vrijedi u sva tri
  ponavljanja, pa je relativna greška 0.
- **Konstantna razlika je 4.078 B** u svih 12 izvršenja, uključujući
  zagrijavanja, i ne zavisi od $K_f$. Taj iznos odgovara prometu koji nastaje
  izvan mjerenih prozora dohvata: uspostavi veze, TLS-u i otvaranju i
  zatvaranju kursora. Njegov sastav nije posebno raščlanjen.
- **Sav promet ide kroz tunel.** Nijedan paket s porta 5432 US koordinatora
  nije stigao mimo `wg0`. Vanjski šifrovani WireGuard UDP promet je ~1,09 ×
  unutrašnji IP promet za krak `long`.
- **Prazan prozor.** Kontrolni prozor bez upita izbrojao je 0 B.

## C. H4: skriveni regionalni rad iza malog WAN priliva

Upiti su preuzeti nepromijenjeni iz EXP 3 u
`local/cell-2vcpu-20261202/run_2vcpu_experiments.py`, uz
`citracer.capture_executor_segments=on`. Svako stanje ima 3 mjerena ponavljanja.

| Stanje | Trajanje (medijan) | FDW bajtovi | `t_reg` | Preraspodjela unutar regiona $D_{rep}$ |
| --- | ---: | ---: | ---: | ---: |
| kolocirano | 204,9 ms | 838 | 135,9 ms | 0 |
| repartition | 9.209,7 ms | 838 | 9.094,9 ms | 31.974.604 B |

Oba stanja vraćaju isti rezultat i isti FDW priliv. Repartition je 44,9 ×
sporiji, a preraspodjela unutar regiona je ~38.000 × veća od WAN priliva.
H4 obrazac se održava i s 3 × 2 vCPU workera i na stvarnom WAN-u. Ovaj par
čita samo EU granu, pa US WAN u njemu ne učestvuje.

## D. Režijski trošak (ABBA, 6 blokova)

Isti SQL kao `q01_detail` (dvije grane, $K_f$ 63 + 63). Krak `idle` je psql
na GAC-u s instaliranom, ali neaktivnom ekstenzijom, a krak `full` je
izvršenje preko kontrolera s punim snimanjem.

| Blok | Redoslijed | idle ms | full ms | Režija |
| ---: | --- | ---: | ---: | ---: |
| 1 | idle prvi | 8.246,3 | 8.277,0 | +0,37% |
| 2 | full prvi | 8.263,6 | 8.296,4 | +0,40% |
| 3 | idle prvi | 8.254,5 | 8.315,0 | +0,73% |
| 4 | full prvi | 8.269,2 | 8.306,9 | +0,46% |
| 5 | idle prvi | 8.291,6 | 8.289,1 | −0,03% |
| 6 | full prvi | 8.102,8 | 8.295,9 | +2,38% |

Medijan je **+0,43%** (95% bootstrap interval 0,17–1,56%, 10.000 uzoraka po
blokovima, seed 20261207), a medijan apsolutne razlike 35,3 ms. Gornja granica
intervala potiče od bloka 6, čiji je `idle` ~150 ms brži od ostalih.

**Ograničenje mjerenja.** Krakovi nemaju potpuno istu granicu: `idle` mjeri
od pokretanja psql procesa do kraja ispisa, a `full` mjeri
`execution.duration_ms`. Krak `idle` zato sadrži i pokretanje procesa i
lokalnu konekciju, pa je procjena režije prije donja nego gornja granica.

## Odstupanja i ograničenja

1. **Blok B nije odgovorio na svoje pitanje** zbog guranja agregata na
   udaljeni čvor (opisano gore). Dopuna B2 je napisana i zamrznuta nakon
   analize, ali prije svog prvog izvršenja. Mijenja samo SQL oblik i dodaje
   jedan nivo $K_f$.
2. **Predviđanje za blok A „nagib $\ge$ 74 ms“** je ispunjeno, ali linearni
   model s jednim nagibom je pojednostavljenje. Tačniji opis je: jedan RTT po
   dohvatu plus vrijeme prenosa koje zavisi od veličine paketa.
3. **PostgreSQL 18.7 naspram 18.4**, 2 regiona × 3 workera naspram
   3 × 2 i 2 vCPU naspram 1 vCPU: ćelija nije kopija glavnog klastera. Brojevi
   se porede po obrascu i omjeru, ne apsolutno.
4. **Jedno mjerenje RTT-a prije i jedno poslije kampanje.** RTT se tokom
   kampanje promijenio za ~2 ms. Za omjere je korištena srednja vrijednost.

## Reprodukcija

Iz korijena monorepozitorija, dok je ćelija podignuta:

```sh
python3 -B local/wan-replikacija-eu-us-wan-2c-20261207/prepare.py   # preflight, podaci, FDW, provjere
python3 -B local/wan-replikacija-eu-us-wan-2c-20261207/run.py       # blokovi A–D (preskače prihvaćene korake)
python3 -B local/wan-replikacija-eu-us-wan-2c-20261207/b2.py        # dopuna B2
cd local/wan-replikacija-eu-us-wan-2c-20261207
node analyze.mjs && python3 -B summarize.py                         # runs-branches.json, results.json
sha256sum -c SHA256SUMS
```

`analyze.mjs` koristi `macroProfile.bundle.mjs`, bundle zvanične funkcije
`buildMacroProfile` iz trenutnog `citracer-ui` izvora.
