# Replikacija na stvarnoj transatlantskoj federaciji (`eu-us-wan-2c`, AMS–EWR, 2 vCPU)

Ovaj paket čuva kurirane sažetke, zamrznute protokole i rezultate po granama za
dvije ciljane kampanje na stvarno geo-distribuiranoj dvojezgrenoj ćeliji
`eu-us-wan-2c` (GAC i EU u Amsterdamu `ams`, US u New Jerseyju `ewr`, javni WAN
kroz WireGuard tunel `wg0`, RTT `74,5–78,4 ms`, PostgreSQL `18.7`, Citus `14.0-1`,
bez `tc netem` emulacije). Sirovi paketi tragova ostaju arhivirani lokalno izvan Gita.

## Sadržaj

1. **[`wan-2w/`](wan-2w/README.md)** — **1:1 par LAN ↔ stvarni WAN** sa 7 čvorova
   (`GAC + 2 × (1 koordinator + 2 workera)`, bajt-identičan 1M skup i 16/16 shardova
   po workeru kao u [`cell-2vcpu-v1`](../cell-2vcpu-v1/README.md)):
   - `W1/E2`: `GAC join` (`fetch_size=1000`) `18.020 ms` naspram `regional pushdown`
     `459 ms` (**39,2×** ubrzanje; na LAN-u `4,43×`), uz linearnost $t_{\mathrm{ost,US}}$
     po broju dohvata $K_f$ ($R^2 = 0{,}997$), identičnih `4.170` privremenih blokova na
     GAC-u i `0 B` greške kontrasta `TCP_INFO` prema `nftables` na `wg0`.
   - `W2/E3` (H4 na US-u preko WAN-a): bajt-identičnih `838 B` FDW izlaza i `31,97 MB`
     skrivene preraspodjele ($h_s = 93{,}89\%$), dok stvarno WAN čekanje čini tek `2,7%`
     ukupnog trajanja.
   - `W3/E4` (ABBA režijski trošak): medijan **`+0,32%`** (~`100 ms`, 95% bootstrap
     `−0,23%` do `+2,49%`, na 30 s upitu; `idle` krak uključuje pokretanje `psql`).
   - Sva 24 mjerena traga `valid`/`complete`, `0` gubitaka i 31/31 valjanih vremenskih budžeta.

2. **[`wan-3w/`](wan-3w/README.md)** — **stvarna WAN provjera na 9 čvorova**
   (3 × 2 vCPU workera po regionu, logistička shema `freight_v1` + 1M sintetički skup):
   - Blok A: na `Q01 detail` (`~21 kB` po dohvatu) stvarni WAN košta **1,43 × RTT**
     (praktično jednako `tc netem` panelu `1,41×`), a udvostručenje $K_f$ pri istim
     bajtovima košta **75,0 ms = 0,97 RTT** ($R^2 = 0{,}989$).
   - Blok B2: kontrasti `TCP_INFO` prema `nftables` na `wg0` poklapaju se **do bajta**
     (`0 B` greške u sva tri ponavljanja, uz fiksni okvir konekcije/kursora `4.078 B`).
   - Blok C (H4) i Blok D (ABBA): `44,9×` usporenje pri `838 B` FDW izlaza i `~32 MB`
     preraspodjele; režijski trošak **`+0,43%`** (`~35 ms`, 95% bootstrap `0,17–1,56%`).
