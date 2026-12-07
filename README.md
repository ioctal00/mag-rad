# Citracer: prateći softverski artefakt magistarskog rada

Ovaj repozitorij donosi samostalni javni paket izvornog koda, SQL upita,
generatora podataka, infrastrukturnih definicija, izvršenih evaluacijskih
bilježnica i verifikovanih eksperimentalnih dokaza za magistarski rad:

> **Karakterizacija režima izvršavanja globalnih analitičkih SQL upita u
> geo-distribuiranim PostgreSQL/Citus klasterima**

Trajna referenca navedena u Prilogu A rada je
`http://eldinhelja.com/refs/mthesis-citracer`.

## Brzi pristup SQL upitima i ključevima iz rada

Za direktan pregled punog SQL koda svih analiziranih upita dostupan je glavni
pretraživi katalog [`benchmarks/KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md).
Katalog objedinjuje inline SQL tekstove i stabilne ključeve iz rukopisa i
Priloga B, uključujući `sql:izvjestaj-11-polazni`, `sql:izvjestaj-11-spusteni`,
`sql:h4-par1-nekolocirano` s pogledom `mr_joined_events_repartition`,
`sql:h1-raspored-worker-1`, `sql:gac-heavy-finalization`,
`sql:three-region-count`, logističke upite od `Q01` do `Q09` te `TPC-H` upite
od `Q1` do `Q22`. Izdvojeni primjeri vodećih poglavlja nalaze se i u direktoriju
[`benchmarks/reprezentativni-sql/`](benchmarks/reprezentativni-sql/README.md).

## Obuhvat paketa i zasebna arhiva sirovih tragova

Zbog ukupne veličine od **14,02 GiB** raspakovano (**5,4 GiB** zapakovana
arhiva `citracer-tragovi-i-podaci.zip`, `12.968` datoteka u sedam cjelina od
`00-dataset-i-katalog` do `06-stvarni-wan-transatlantski`), sirovi paketi
snimljenih tragova nisu dio ovog Git repozitorija, nego su dostupni na
zasebnom Google Drive linku:

- **Eksterna arhiva sirovih tragova i skupova podataka (Google Drive):**
  <https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link>
- **Kriptografski potpis arhive (`citracer-tragovi-i-podaci.zip`, SHA-256):**
  `488825c05e877d422568aa1afb0f7f388c422b6e1362cfb53b1c6e524d826752`

Identiteti ključnih arhiviranih cjelina i pripadajuće `SHA-256` kontrolne sume
nalaze se u manifestu [`provenance/archived-traces.json`](provenance/archived-traces.json)
i vodiču [`provenance/PORIJEKLO_I_REPRODUKCIJA.md`](provenance/PORIJEKLO_I_REPRODUKCIJA.md).
LaTeX izvori rukopisa, opcioni web klijent (`citracer-ui`) i interne radne
bilješke izostavljeni su iz javnog paketa.

## Struktura paketa usklađena s Prilogom A rada

| Direktorij | Poglavlja rada | Sadržaj i uloga |
| --- | --- | --- |
| [`benchmarks/`](benchmarks/README.md) | Poglavlja 5 do 9 i Prilog B | Glavni katalog SQL upita ([`KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md)), izdvojeni primjeri ([`reprezentativni-sql/`](benchmarks/reprezentativni-sql/README.md)), protokoli mjerenja ([`baseline/`](benchmarks/baseline/README.md)), upareni režijski trošak, logistički prenos, `TPC-H SF=1` i pomoćne skripte ([`scripts/`](benchmarks/scripts/)). |
| [`citracer/`](citracer/README.md) | Poglavlja 4 i 5 | PostgreSQL 18 C ekstenzija (`citracer_pg`), agent čvora, kontroler, rekonstrukcija traga, fizički obračun, diferencijalno poređenje, makro-profil, JSON sheme i jedinični testovi. |
| [`datasets/`](datasets/README.md) | Poglavlje 6 | Deterministički generator regionalnih podataka (`citus-datagen`), 41 YAML profil korpusa, katalog izvršenja i definicije sintetičke, logističke i `TPC-H SF=1` sheme. |
| [`dokazi/`](dokazi/README.md) | Poglavlja 6 do 10 | Verifikovani dokazi (`01` do `12`), kriptografske kontrolne sume (`SHA256SUMS`) i skripte za provjeru ključnih brojeva rada, uključujući četverorežimski trošak, `nftables`, `pg_stat_database`, dvojezgrenu ćeliju, stvarnu transatlantsku WAN replikaciju (`cell-2vcpu-wan-v1/`), kampanju od 500 tragova, panel od `S0` do `S5` i WAN prenos od 42 traga. |
| [`evaluacija/`](evaluacija/README.md) | Poglavlja 7 do 10 | Četiri izvršene Jupyter bilježnice za hipoteze H4, H1, H2 i H3, kompaktni `SHA-256` zaključani ulazi (`podaci/`) i skripta `pokreni_evaluaciju.py` sa 126 automatskih provjera. |
| [`infra/`](infra/README.md) | Poglavlja 6 i 8 | Terraform i Ansible konfiguracije za topologiju od deset čvorova, izolovanu dvojezgrenu ćeliju i transatlantsku ćeliju s WireGuard tunelom (`eu-us-wan-2c.yml`), emulaciju kašnjenja (`tc netem`), `.env.example` i instalaciju Citracera. |
| [`provenance/`](provenance/README-paket-provjere.md) | Cijeli rad | Karta veze poglavlja rada s dokazima, potpisi fiksiranih modela i manifest zasebne arhive sirovih tragova. |

## Mjerni ugovori i nepromjenjive granice

Pri čitanju koda, tragova i dokaznih tabela važe sljedeća pravila:

1. **Bez dvostrukog brojanja privremenog upisa:** brojač `Temp Written Blocks`
   u PostgreSQL-u je kumulativan kroz podstablo. Čita se isključivo u korijenu
   lokalnog plana i sabira preko disjunktnih planova.
2. **Potpun obračun koordinatora:** $T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$,
   što spaja vanjski plan nivoa 0 i disjunktni unutrašnji podplan
   `citus_internal_stage_plan` nivoa 1.
3. **Nedostajuća mjera nije nula:** nepotpuni zapisi (na primjer pri
   prekoračenju zaštitnog budžeta događaja ili nepotpunom skupu planova
   workera) nose oznaku nepotpunosti ili donje granice i nikada se ne zamjenjuju
   nulom.
4. **Razdvojene mrežne i memorijske veličine:** FDW TCP bajtovi ($B$),
   materijalizovana regionalna preraspodjela ($D_{\mathrm{rep}}$), slanje
   kopija podplana ($D_{\mathrm{bc}}$) i privremeni upis operatora ($T$) nikada
   se ne miješaju niti sabiraju zajedno.
5. **Zaključani dokazi:** datoteke obuhvaćene manifestima `SHA256SUMS`
   (`dokazi/`, `dokazi/06-reprezentacije-v1/`, `dokazi/07-faza2-obuhvat/`,
   `dokazi/08-revizija/`, `dokazi/09-tpch-prenos/`, `dokazi/10-tpch-mreza/`,
   `dokazi/11-dopunska-validacija/`, `dokazi/12-makro-profil-i-prenos/`,
   `evaluacija/podaci/`) čuvaju izvorni sadržaj radi kriptografske provjerljivosti.

## 1. Brza offline provjera bez baze i cloud resursa

Za lokalnu provjeru potrebni su Python 3.11 ili noviji (`numpy`, `pandas`,
`matplotlib`, `Pillow`, `pytest`) te alat `uv` za testove infrastrukture. Sve
komande pokreću se iz korijena paketa:

```sh
# 1. Kriptografske sume zaključanih dokaza
(cd dokazi && sha256sum -c SHA256SUMS)
(cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS)
(cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS)
(cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
(cd dokazi/12-makro-profil-i-prenos && sha256sum -c SHA256SUMS)

# 2. Verifikacija numeričkih tvrdnji iz rada
python3 dokazi/verify_thesis_numbers.py
python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py
python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py
python3 dokazi/08-revizija/ponovi.py
python3 dokazi/09-tpch-prenos/provjeri.py
python3 dokazi/10-tpch-mreza/provjeri.py --prenos dokazi/09-tpch-prenos
python3 benchmarks/tpch-prenos/dopuna-sf1/provjeri.py

# 3. Četiri evaluacijske bilježnice (126 provjera bez Jupytera)
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)
python3 evaluacija/pokreni_evaluaciju.py --provjeri

# 4. Jedinični i ugovorni testovi koda i infrastrukture
(cd citracer && PYTHONPATH=src:. python3 -m pytest -q)
(cd datasets/citus-datagen && PYTHONPATH=src python3 -m pytest -q)
make -C infra test
bash -n infra/common-scripts/*.sh
```

## 2. Opciona reprodukcija uživo

Detaljan postupak podizanja klastera, učitavanja podataka i pokretanja kampanja
nalazi se u dokumentima [`infra/README.md`](infra/README.md),
[`datasets/README.md`](datasets/README.md) i
[`benchmarks/README.md`](benchmarks/README.md):

```sh
# Lokalne ENV varijable (upis u ~/.config/master-regimes-infra/env, 0600)
make -C infra configure-env
. "$HOME/.config/master-regimes-infra/env"

# Glavna topologija od deset čvorova iz svježeg klona:
make -C infra state-init-fresh
make -C infra eu-us-gac-vps-up
make -C infra citracer-stack-deploy TOPOLOGY=eu-us-gac-vps
# Gašenje: make -C infra eu-us-gac-vps-down

# Ili izolovana dvojezgrena ćelija (7 × 2 vCPU, 2 GiB RAM):
make -C infra cell-up      CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c
make -C infra cell-destroy CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c
```

## Napomena o historijskim manifestima

Apsolutne putanje koje se pojavljuju isključivo u `SHA-256` zaključanim
historijskim manifestima (`dokazi/01` do `dokazi/06`,
`benchmarks/baseline/konkurencija/ponavljanja.json` i
`benchmarks/reprezentacije-v1/protokol/experiment_protocol.md`) sačuvane su bez
izmjena kako bi kriptografske kontrolne sume ostale važeće.
