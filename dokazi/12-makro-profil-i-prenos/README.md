# Makro-profil, ciljani kontrasti i prospektivni H3 paneli (`12-makro-profil-i-prenos`)

Ovaj direktorij objedinjuje kompaktne verifikovane sažetke prospektivnih kampanja koje podupiru **Poglavlje 7** (izgradnja hijerarhijskog makro-profila, glavna kampanja od 500 mjerenja i vođena dijagnoza) i **Poglavlje 8** (kontrolisani odziv kroz stanja S0 do S5 i WAN prenos na logističkoj i TPC-H shemi). Sirovi paketi tragova čuvaju se izvan Git repozitorija.

## Sastav

| Poddirektorij | Poglavlje rada | Ključni fajlovi i obuhvat |
| --- | --- | --- |
| [`h1-kampanja-500/`](h1-kampanja-500/) | Pogl. 7 (`O1`) | `protokol.md`, `izvrsenja.csv`, `novi-brojaci.csv`, `fdw-grane.csv`, `preraspodjela.csv`, `profili.csv`, `ishod.json`, `obnova-m16-manifest.csv`: kampanja od 500 mjerenih izvršenja (31 SQL familija, 13 uslova: 416 sintetička i 84 `TPC-H SF=1`; 500 od 500 potpun budžet korijena plana, 452 potpuna na licu mjesta i 500/500 nakon determinističke offline obnove 48 tragova preraspodjele nad istim sirovim paketima bez promjene ijednog brojača, 0 izgubljenih događaja). |
| [`h1-mikro-panel/`](h1-mikro-panel/) | Pogl. 7 (§7.3, §7.5) | `tabele.md`, `sazetak.json`: pojedinačni kontrolni ogledi (ukupno 33 snimka): provjera slanja kopija podplana $D_{\mathrm{bc}}$ (`A1`, `A2` do `166.962 B`), vođeni GAC zahvat (`B1`: `work_mem 64kB/2` na `1MB/32`, `18.152` na `0` blokova), isto EU spajanje kroz tri sloja (`B2`: GAC `294,8 ms`, workeri `96,4 ms`, koordinator `377,9 ms`) i zamjena vrućeg workera (`B3`). |
| [`h3-makro-panel-s0-s5/`](h3-makro-panel-s0-s5/) | Pogl. 8 (§8.1 i §8.2) | `protocol.json`, `runs-profile.csv`, `state-medians.json`: faktorski ogled `3 SQL oblika × 6 stanja (S0 do S5) × 5 ponavljanja` (90 mjerenih izvršenja uz zagrijavanja i povratne kontrole; u 14 od 15 poređenja operatori su nepromijenjeni, a u 15. je zabilježen stvarni prelaz `Hash Join` u `Merge Join` u stanju S4 na nekolociranom spajanju). |
| [`h3-wan-prenos/`](h3-wan-prenos/) | Pogl. 8 (§8.3) | `protocol.json`, `datasets.json`, `runs-profile.csv`, `summary.json`: WAN kašnjenje `0` prema `+60 ms` na 2 logistička i 3 TPC-H upita (42 snimanja sa zagrijavanjima i povratnim kontrolama, $r = 0{,}997$). |

## Napomena o potpunom obračunu koordinatora ($T_c$)

U tabeli `h1-mikro-panel/tabele.md` kolona koordinatora bilježi vanjski plan ($T_{c,\mathrm{outer}}$: `3.624` bloka u `B1`, `4.776` blokova u `B2`), dok potpuni obračun koordinatora u Poglavlju 5 i Poglavlju 7 rada uključuje i disjunktni unutrašnji podplan `citus_internal_stage_plan` ($T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$: ukupno `22.411` blokova u `B1`, odnosno `5.544` bloka u `B2`).

## Provjera kontrolnih suma

```sh
(cd dokazi/12-makro-profil-i-prenos && sha256sum -c SHA256SUMS)
```
