# Makro-profil, ciljani kontrasti i prospektivni H3 paneli (`12-makro-profil-i-prenos`)

Ovaj direktorij objedinjuje kompaktne verifikovane sažetke prospektivnih kampanja koje podupiru **Poglavlje 7** (izgradnja hijerarhijskog makro-profila, provjera vremenskog budžeta na 500 izvršenja i vođena dijagnoza) i **Poglavlje 8** (kontrolisani odziv kroz stanja S0 do S5 i WAN prenos na logističkoj i TPC-H shemi). Sirovi paketi tragova čuvaju se izvan Git repozitorija.

## Sastav

| Poddirektorij | Poglavlje rada | Ključni fajlovi i obuhvat |
| --- | --- | --- |
| [`h1-kampanja-500/`](h1-kampanja-500/) | Pogl. 7 (§7.4) i Prilog A.1 | `protokol.md`, `izvrsenja.csv`, `novi-brojaci.csv`, `fdw-grane.csv`, `fdw-kasnjenje-reziduali.csv`, `preraspodjela.csv`, `profili.csv`, `ishod.json`, `obnova-m16-manifest.csv`: kampanja od 500 mjerenih izvršenja (31 SQL familija, 13 uslova: 416 sintetička i 84 `TPC-H SF=1`; 500 od 500 potpun budžet korijena plana, 452 potpuna na licu mjesta i 500/500 nakon determinističke offline obnove 48 tragova preraspodjele nad istim sirovim paketima bez promjene ijednog brojača, 0 izgubljenih događaja). Datoteka `fdw-kasnjenje-reziduali.csv` (80 grana iz 64 FDW izvršenja) čuva po grani vremena `foreign_scan_ms`, `regional_ms` i `fdw_rezidual_ms` za jednoregionalnu asimetriju kašnjenja (`+8 ms` samo EU naspram kontrolne US grane i povratka u `fdw-obnova`). |
| [`kalibracija-okruzenja/`](kalibracija-okruzenja/) | Pogl. 6 (§6.1, Slika 23) | `hardware-per-node.csv`, `hardware-README.md`, `network_config.json`, `network-README.md`: hardverska kalibracija 10 čvorova (RAM i disk) i aktivna mrežna proba kroz 24 smjera osnovne mreže uz selektivne `tc netem` probe (`+8 ms` samo EU: `8,51 ms` naspram kontrolne APAC grane `0,44 ms`; `+20 ms`, `30 Mbit/s` EU: `21,20 ms` / `27,1 Mbit/s`; `restored`: `0,42 ms`). |
| [`h1-mikro-panel/`](h1-mikro-panel/) | Pogl. 7 (§7.3, §7.5) | `tabele.md`, `sazetak.json`: pojedinačni kontrolni ogledi (ukupno 33 snimka): provjera slanja kopija podplana $D_{\mathrm{bc}}$ (`A1`, `A2` do `166.962 B`), vođeni GAC zahvat (`B1`: `work_mem 64kB/2` na `1MB/32`, `18.152` na `0` blokova), isto EU spajanje kroz tri sloja (`B2`: GAC `294,8 ms`, workeri `96,4 ms`, koordinator `377,9 ms`) i zamjena vrućeg workera (`B3`). |
| [`h3-makro-panel-s0-s5/`](h3-makro-panel-s0-s5/) | Pogl. 8 (§8.1 i §8.2) | `protocol.json`, `runs-profile.csv`, `state-medians.json`: faktorski ogled `3 SQL oblika × 6 stanja (S0 do S5) × 5 ponavljanja` (90 mjerenih izvršenja uz zagrijavanja i povratne kontrole; u 14 od 15 poređenja operatori su nepromijenjeni, a u 15. je zabilježen stvarni prelaz `Hash Join` u `Merge Join` u stanju S4 na nekolociranom spajanju). |
| [`h3-wan-prenos/`](h3-wan-prenos/) | Pogl. 8 (§8.3) | `protocol.json`, `datasets.json`, `runs-profile.csv`, `summary.json`: WAN kašnjenje `0` prema `+60 ms` na 2 logistička i 3 TPC-H upita (42 snimanja sa zagrijavanjima i povratnim kontrolama, $r = 0{,}997$). |
| [`h3-logistika-faktorski/`](h3-logistika-faktorski/) | Pogl. 8 (§8.3) | `protocol.json`, `runs-profile.csv`, `state-medians.json`, `contrasts.json`, `preflight.json`, `postflight.json`: faktorski panel na nezavisnoj logističkoj shemi (`258` mjerenih izvršenja, `348` ukupno sa zagrijavanjima i kontrolama, `16` SQL oblika, `6` stanja, `70` poređenja prema `L0`; `67/70` operatora, `69/70` po kriteriju §8.1, jednofaktorski opstanak `6/6` WAN, `14/16` za 90/10 i `2×`, `8/16` za `4×` i `2×+90/10`). |
| [`zauzece-diska-citracer/`](zauzece-diska-citracer/) | Pogl. 6 (§6.3) | `live-audit-summary.json`, `before-results.json`, `after-results.json`: audit `1.389` snimaka (`33,64 GB`) na kontroleru i živo poređenje prije/poslije optimizacije skladištenja (`27×–30×` manje zauzeće na četiri analitička profila, `11,3×` na 125k CSV profilu, `0 B` neto prirast na DB čvorovima). |

## Napomena o potpunom obračunu koordinatora ($T_c$)

U tabeli `h1-mikro-panel/tabele.md` kolona koordinatora bilježi vanjski plan ($T_{c,\mathrm{outer}}$: `3.624` bloka u `B1`, `4.776` blokova u `B2`), dok potpuni obračun koordinatora u Poglavlju 5 i Poglavlju 7 rada uključuje i disjunktni unutrašnji podplan `citus_internal_stage_plan` ($T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$: ukupno `22.411` blokova u `B1`, odnosno `5.544` bloka u `B2`).

## Balans po čvorovima i parovima shardova

[Osam zadataka sa Slike 29](h1-kampanja-500/parovi-shardova.csv) potiče iz
izvršenja `m15_prava_p16_rute_2_svi` u [popisu kampanje](h1-kampanja-500/izvrsenja.csv).
U arhivi tragova za to izvršenje otvori
`02-makro-profil-h1/kampanja-500/runs/m15_prava_p16_rute_2_svi/a1/trace.json`.
Iz `diagnostic_metrics.task_distribution.executions` za svaki zadatak preuzeti su
čvor, identifikator zadatka i dva skena iz `scan_measurements`. Zbir njihovih
vrijednosti `input_rows` daje broj baznih redova po paru shardova. Sabiranjem
po čvoru dobija se lijevi dio slike.

## Provjera kontrolnih suma

```sh
(cd dokazi/12-makro-profil-i-prenos && sha256sum -c SHA256SUMS)
```
