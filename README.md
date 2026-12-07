# Citracer — prateći softverski artefakt magistarskog rada

> **Karakterizacija režima izvršavanja globalnih analitičkih SQL upita u
> geo-distribuiranim PostgreSQL/Citus klasterima**

| Brzi linkovi | Adresa |
| --- | --- |
| **Javni Citracer UI (demo)** | <https://ptfdemo.eldinhelja.com/> |
| **Skupovi podataka i arhiva sirovih tragova (Google Drive)** | <https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link> |
| **Trajna adresa repozitorija** | <https://eldinhelja.com/refs/citracer> |
| **Katalog svih SQL upita iz rada** | [`benchmarks/KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md) |

## Šta sadrži ovaj repozitorij

Ovaj repozitorij sadrži samostalni javni paket izvornog koda, SQL upita,
generatora podataka, infrastrukturnih definicija, izvršenih evaluacijskih
bilježnica i `SHA-256` verifikovanih dokaza za alat **Citracer** i eksperimente
provedene u magistarskom radu.

- **Javni Citracer UI ([ptfdemo.eldinhelja.com](https://ptfdemo.eldinhelja.com/))**
  omogućava neposredan pregled snimljenih distribuiranih tragova, hijerarhijskog
  makro-profila i poređenja dva izvršenja bez lokalne instalacije.
- **Eksterna arhiva sirovih tragova i skupova podataka ([Google Drive](https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link))**
  sadrži sve sirove i kanonske tragove (`14,02 GiB` raspakovano, `5,4 GiB`
  zapakovana arhiva `citracer-tragovi-i-podaci.zip`, `12.968` datoteka u sedam
  cjelina od `00-dataset-i-katalog` do `06-stvarni-wan-transatlantski`).
  - `SHA-256` potpis arhive `citracer-tragovi-i-podaci.zip`:
    `488825c05e877d422568aa1afb0f7f388c422b6e1362cfb53b1c6e524d826752`
  - Manifesti i kontrolne sume nalaze se u
    [`provenance/archived-traces.json`](provenance/archived-traces.json) i
    [`provenance/PORIJEKLO_I_REPRODUKCIJA.md`](provenance/PORIJEKLO_I_REPRODUKCIJA.md).

LaTeX izvori rukopisa, izvorni kod web klijenta (`citracer-ui`) i interne radne
bilješke izostavljeni su iz ovog paketa.

## Struktura repozitorija (usklađena s Prilogom A rada)

| Direktorij | Poglavlja rada | Sadržaj i uloga |
| --- | --- | --- |
| [`citracer/`](citracer/README.md) | Poglavlja 4 i 5 | PostgreSQL 18 C ekstenzija (`citracer_pg`), agent čvora, kontroler, rekonstrukcija traga, fizički obračun, diferencijalno poređenje, makro-profil, JSON sheme i jedinični testovi. |
| [`datasets/`](datasets/README.md) | Poglavlje 6 | Deterministički generator regionalnih podataka (`citus-datagen`), 41 YAML profil korpusa, katalog izvršenja i definicije dvije sintetičke baze podataka te `TPC-H SF=1` sheme. |
| [`benchmarks/`](benchmarks/README.md) | Poglavlja 5 do 9 i Prilog B | Glavni katalog SQL upita ([`KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md)), izdvojeni primjeri ([`reprezentativni-sql/`](benchmarks/reprezentativni-sql/README.md)), protokoli mjerenja ([`baseline/`](benchmarks/baseline/README.md)), upareno dodatno opterećenje, logistički prenos, `TPC-H SF=1` i pomoćne skripte ([`scripts/`](benchmarks/scripts/)). |
| [`dokazi/`](dokazi/README.md) | Poglavlja 6 do 10 | Verifikovani dokazi (`01` do `12`), `SHA256SUMS` i skripte za provjeru brojeva iz rada: četverorežimsko dodatno opterećenje, `nftables`, `pg_stat_database`, dvojezgrena ćelija, stvarna transatlantska WAN replikacija (`cell-2vcpu-wan-v1/`), kampanja od 500 tragova, panel od `S0` do `S5` i WAN prenos od 42 traga. |
| [`evaluacija/`](evaluacija/README.md) | Poglavlja 7 do 10 | Četiri izvršene Jupyter bilježnice za hipoteze H4, H1, H2 i H3, kompaktni `SHA-256` zaključani ulazi (`podaci/`) i skripta `pokreni_evaluaciju.py` sa 126 automatskih provjera. |
| [`infra/`](infra/README.md) | Poglavlja 6 i 8 | Terraform i Ansible konfiguracije za topologiju od deset čvorova, izolovanu dvojezgrenu ćeliju i transatlantsku ćeliju s WireGuard tunelom (`eu-us-wan-2c.yml`), emulaciju kašnjenja (`tc netem`), `.env.example` i instalaciju Citracera. |
| [`provenance/`](provenance/README-paket-provjere.md) | Cijeli rad | Karta veze poglavlja rada s dokazima, potpisi fiksiranih modela i manifest zasebne arhive sirovih tragova. |

## Brzi pristup SQL upitima iz rada

Za direktan pregled punog SQL koda svih analiziranih upita otvori pretraživi
katalog [`benchmarks/KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md). Katalog
objedinjuje inline SQL tekstove i stabilne ključeve iz rukopisa i Priloga B:

- vodeći izvještaj: `sql:izvjestaj-11-polazni` i `sql:izvjestaj-11-spusteni`
- skriveni regionalni rad i raspored shardova: `sql:h4-par1-nekolocirano` (s pogledom `mr_joined_events_repartition`) i `sql:h1-raspored-worker-1`
- mjerenje dodatnog opterećenja: `sql:gac-heavy-finalization` i `sql:three-region-count`
- nezavisne baze podataka: logistički upiti od `Q01` do `Q09` te standardni `TPC-H` upiti od `Q1` do `Q22`

Izdvojeni primjeri vodećih poglavlja nalaze se i u direktoriju
[`benchmarks/reprezentativni-sql/`](benchmarks/reprezentativni-sql/README.md).

## 1. Brza offline provjera (bez baze i cloud resursa)

Za lokalnu provjeru potrebni su Python 3.11+ (`numpy`, `pandas`, `matplotlib`,
`Pillow`, `pytest`) i alat `uv` za testove infrastrukture. Sve komande pokreću
se iz korijena repozitorija:

```sh
# 1. Kriptografske kontrolne sume zaključanih dokaza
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

# 3. Četiri evaluacijske bilježnice (126 provjera bez pokretanja Jupytera)
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)
python3 evaluacija/pokreni_evaluaciju.py --provjeri

# 4. Jedinični i ugovorni testovi koda, generatora i infrastrukture
(cd citracer && PYTHONPATH=src:. python3 -m pytest -q)
(cd datasets/citus-datagen && PYTHONPATH=src python3 -m pytest -q)
make -C infra test
bash -n infra/common-scripts/*.sh
```

## 2. Opciona reprodukcija uživo

Detaljan postupak podizanja klastera, učitavanja podataka i pokretanja kampanja
opisan je u dokumentima [`infra/README.md`](infra/README.md),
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
   radnih čvorova) nose oznaku nepotpunosti ili donje granice i nikada se ne
   zamjenjuju nulom.
4. **Razdvojene mrežne i memorijske veličine:** FDW TCP bajtovi ($B$),
   materijalizovana regionalna preraspodjela ($D_{\mathrm{rep}}$), slanje
   kopija podplana ($D_{\mathrm{bc}}$) i privremeni upis operatora ($T$) nikada
   se ne miješaju niti sabiraju zajedno.
5. **Zaključani dokazi:** datoteke obuhvaćene manifestima `SHA256SUMS`
   (`dokazi/`, `dokazi/06-reprezentacije-v1/`, `dokazi/07-faza2-obuhvat/`,
   `dokazi/08-revizija/`, `dokazi/09-tpch-prenos/`, `dokazi/10-tpch-mreza/`,
   `dokazi/11-dopunska-validacija/`, `dokazi/12-makro-profil-i-prenos/`,
   `evaluacija/podaci/`) čuvaju izvorni sadržaj radi kriptografske provjerljivosti.

## Napomena o historijskim manifestima

Apsolutne putanje koje se pojavljuju isključivo u `SHA-256` zaključanim
historijskim manifestima (`dokazi/01` do `dokazi/06`,
`benchmarks/baseline/konkurencija/ponavljanja.json` i
`benchmarks/reprezentacije-v1/protokol/experiment_protocol.md`) sačuvane su bez
izmjena kako bi kriptografske kontrolne sume ostale važeće.
