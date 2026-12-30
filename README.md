# Citracer — prateći softverski artefakt magistarskog rada

> **Karakterizacija režima izvršavanja globalnih analitičkih SQL upita u
> geo-distribuiranim PostgreSQL/Citus klasterima**

**Verzija artefakta uz rad · 2026.12.30**

[Karta izvora](provenance/README-paket-provjere.md) prati numeraciju svih
25 tabela u IEEE i APA izdanju rada. Promjena memorije na GAC-u prikazana
je na Slici 33. Rezultati za regionalne putanje u Tabeli 17 dopunjeni su
[provjerom grupisanja cijelih epizoda](evaluacija/osjetljivost/epizode.py).

Izdanje od 30. decembra donosi [provjeru uparivanja grana za H1](evaluacija/osjetljivost/provjeri_grane.py)
i [provjeru vremenskog budžeta](evaluacija/osjetljivost/provjeri_budzet.py).
Obje provjere koriste postojeću arhivu tragova od 23. decembra.

Uz četiri [bilježnice za H1–H4](evaluacija/README.md), ova verzija sadrži
[poređenja po upitima za H3](evaluacija/h3-odgovori/README.md),
[analize osjetljivosti za H1 i H2](evaluacija/osjetljivost/README.md),
[ponovljena mjerenja 86 putanja](evaluacija/osjetljivost/lokalni-planovi/README.md)
i [kontrolne upite za obračun upisa koordinatora](citracer/tests/native/README.md).

U Poglavlju 8 režim se održao u 14 od 15 poređenja. Bilježnica 04
uz taj nalaz prikazuje i raniji ogled s 18 poređenja.
[Pregled oba ogleda za H3](evaluacija/README.md#dva-sintetička-ogleda-za-h3)
vodi do odgovarajućih mjerenja i postupka obračuna.

| Brzi linkovi | Adresa |
| --- | --- |
| **Javni Citracer UI (demo)** | <https://ptfdemo.eldinhelja.com/> |
| **Snimljena izvršenja i skupovi podataka** | [Google Drive](https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link) · [Provjera ZIP-a i pregled snimaka](provenance/ARHIVA.md) |
| **Trajna adresa repozitorija** | <https://eldinhelja.com/refs/citracer> |
| **Izvori podataka po tabelama u radu** | [Pregled i postupak ponavljanja](provenance/README-paket-provjere.md) |
| **Katalog svih SQL upita iz rada** | [`benchmarks/KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md) |

Za **četiri evaluacijske bilježnice** dovoljni su podaci iz repozitorija.
Za pregled pojedinačnih snimaka u mapi na Google Driveu odaberite
**`citracer-tragovi-i-podaci-2026.12.23.zip`** (8,87 GB). U njemu su već
obje dopune, 07 i 08. [Kontrolna suma](provenance/ARHIVA.sha256) za
cjeloviti ZIP nalazi se u prvom redu.

## Šta sadrži ovaj repozitorij

Ovaj repozitorij sadrži samostalni javni paket izvornog koda, SQL upita,
generatora podataka, infrastrukturnih definicija, izvršenih evaluacijskih
bilježnica i `SHA-256` verifikovanih dokaza za alat **Citracer** i eksperimente
provedene u magistarskom radu.

- **Javni Citracer UI ([ptfdemo.eldinhelja.com](https://ptfdemo.eldinhelja.com/))**
  omogućava neposredan pregled snimljenih distribuiranih tragova, hijerarhijskog
  makro-profila i poređenja dva izvršenja bez lokalne instalacije.
- **[Vodič za arhivu](provenance/ARHIVA.md#gdje-pronaći-izvršenje)** povezuje
  rezultate s pojedinačnim snimcima, uključujući logistički panel za H3,
  ponovljena izvršenja za H1 i H2 te kontrolna mjerenja.

LaTeX izvori rukopisa, izvorni kod web klijenta (`citracer-ui`) i interne radne
bilješke izostavljeni su iz ovog paketa.

## Struktura repozitorija (usklađena s Prilogom A rada)

| Direktorij | Poglavlja rada | Sadržaj i uloga |
| --- | --- | --- |
| [`citracer/`](citracer/README.md) | Poglavlja 4 i 5 | PostgreSQL 18 C ekstenzija (`citracer_pg`), agent čvora, kontroler, rekonstrukcija traga, fizički obračun, diferencijalno poređenje, makro-profil, JSON sheme i jedinični testovi. |
| [`datasets/`](datasets/README.md) | Poglavlje 6 | Deterministički generator regionalnih podataka (`citus-datagen`), 41 YAML profil korpusa, katalog izvršenja i definicije dvije sintetičke baze podataka te `TPC-H SF=1` sheme. |
| [`benchmarks/`](benchmarks/README.md) | Poglavlja 5 do 9 i Prilog B | Glavni katalog SQL upita ([`KATALOG-UPITA.md`](benchmarks/KATALOG-UPITA.md)), izdvojeni primjeri ([`reprezentativni-sql/`](benchmarks/reprezentativni-sql/README.md)), protokoli mjerenja ([`baseline/`](benchmarks/baseline/README.md)), upareno dodatno opterećenje, logistički prenos, `TPC-H SF=1` i pomoćne skripte ([`scripts/`](benchmarks/scripts/)). |
| [`dokazi/`](dokazi/README.md) | Poglavlja 6 do 10 | Verifikovani dokazi (`01` do `12`), `SHA256SUMS` i skripte za provjeru brojeva iz rada: kalibracija 10 čvorova i jednoregionalna `tc netem` asimetrija (`kalibracija-okruzenja/`, `fdw-kasnjenje-reziduali.csv`), četverorežimsko dodatno opterećenje, `nftables`, `pg_stat_database`, zauzeće diska, dvojezgrena ćelija, stvarna transatlantska WAN replikacija (`cell-2vcpu-wan-v1/`), kampanja od 500 tragova, panel od `S0` do `S5`, WAN prenos i logistički faktorski ogled. |
| [`evaluacija/`](evaluacija/README.md) | Poglavlja 7 do 10 | Četiri izvršene Jupyter bilježnice za hipoteze H4, H1, H2 i H3, kompaktni `SHA-256` zaključani ulazi (`podaci/`), skripta `pokreni_evaluaciju.py` i dodatne provjere [H3](evaluacija/h3-odgovori/README.md) i [osjetljivosti](evaluacija/osjetljivost/README.md). |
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

Za obračune, bilježnice i testove Citracera korišten je CPython 3.12.3.
U zasebnom okruženju verzije iz [popisa zavisnosti](evaluacija/requirements.txt)
instaliraju se naredbom `python3 -m pip install -r evaluacija/requirements.txt`.
Za rad generatora podataka potrebne su i zavisnosti iz [njegove konfiguracije](datasets/citus-datagen/pyproject.toml).
Testovi infrastrukture koriste zasebno okruženje Pythona 3.14 i alat `uv`.
Naredbe se pokreću iz korijena paketa.

```sh
# 1. Kriptografske kontrolne sume zaključanih dokaza
(cd dokazi && sha256sum -c SHA256SUMS)
for d in dokazi/0[6-9]-* dokazi/1[0-2]-*; do
  (cd "$d" && sha256sum -c SHA256SUMS) || exit 1
done

# 2. Verifikacija numeričkih tvrdnji iz rada
python3 dokazi/verify_thesis_numbers.py
python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py
python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py
python3 dokazi/08-revizija/ponovi.py
python3 dokazi/09-tpch-prenos/provjeri.py
python3 dokazi/10-tpch-mreza/provjeri.py --prenos dokazi/09-tpch-prenos
python3 benchmarks/tpch-prenos/dopuna-sf1/provjeri.py

# 3. Četiri evaluacijske bilježnice, H3 i osjetljivost
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)
(cd evaluacija/raspored-zadataka && sha256sum -c SHA256SUMS)
python3 evaluacija/pokreni_evaluaciju.py --provjeri
python3 evaluacija/h3-odgovori/provjeri.py
python3 evaluacija/osjetljivost/provjeri.py
python3 evaluacija/osjetljivost/lokalni-planovi/provjeri.py
python3 evaluacija/primjeri.py

# 4. Jedinični i ugovorni testovi koda, generatora i infrastrukture
(cd citracer && PYTHONPATH=src:. python3 -m pytest -q)
(cd datasets/citus-datagen && PYTHONPATH=src python3 -m pytest -q)
make -C infra test
for f in infra/common-scripts/*.sh; do bash -n "$f" || exit 1; done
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
2. **Upisi koordinatora.** Vanjskom korijenu pribrajaju se upisi pripremnih
   podplanova izvršenih prije njega i lokalnih zadataka u drugim procesima.
   Naredba pokrenuta iz funkcije tokom rada operatora već ulazi u njegov
   brojač. [Kontrolni upiti](citracer/tests/native/README.md) pokazuju
   razliku. Kada nedostaje plan, zabilježeni zbir daje donju granicu za $T_c$.
   [Provjera osjetljivosti](evaluacija/osjetljivost/README.md) izdvaja takve putanje.
   [Obračun po putanjama](evaluacija/osjetljivost/lokalni-planovi/putanje.csv)
   poredi upise u istom novom tragu sa zasebnim lokalnim planovima i bez njih.
   Za H3 [obračun po regionima](evaluacija/h3-odgovori/koordinatori.csv)
   dopunjuje izvorne profile upisima pripremnih podplanova.
   [Pregled po particijama](evaluacija/h3-odgovori/particije.csv) povezuje
   planove i zadatke nekolociranog spajanja u 30 sintetičkih tragova.
3. **Prijem na TCP vezi.** Ukupan prijem na GAC-u i zbir pripisan granama
   provjeravaju se zasebno. Za prvobitne snimke Q22 i Q17 s odstupanjem
   koristi se prijem na vezi. U [lokalnoj provjeri nakon ispravke](evaluacija/osjetljivost/fdw-lokalno.csv)
   zbir odgovara prijemu na svakoj vezi.
4. **Razmjena.** $D_{\mathrm{rep}}$ mjeri veličinu datoteka preraspodjele,
   uključujući lokalne fragmente. Bajtovi na TCP vezi, kopije podplana i
   upisi privremenih blokova prate se odvojeno.
5. **Zaključani dokazi:** datoteke obuhvaćene manifestima `SHA256SUMS`
   (`dokazi/`, `dokazi/06-reprezentacije-v1/`, `dokazi/07-faza2-obuhvat/`,
   `dokazi/08-revizija/`, `dokazi/09-tpch-prenos/`, `dokazi/10-tpch-mreza/`,
   `dokazi/11-dopunska-validacija/`, `dokazi/12-makro-profil-i-prenos/`,
   `evaluacija/podaci/`) čuvaju izvorni sadržaj radi kriptografske provjerljivosti.

## Kako pronaći podatke iz starijih izvještaja

U izvještajima sačuvanim uz izvorna mjerenja neke poveznice vode na
nekadašnje radne direktorije ili prateće bilješke izvan paketa. Putanje
su ostale u izvornom obliku da bi se mogle provjeriti kontrolne sume.
Za pojedinu tabelu u radu koristite [kartu izvora](provenance/README-paket-provjere.md).
[Vodič kroz arhivu](provenance/ARHIVA.md) pokazuje gdje se nalaze snimci
i kako ih povezati s mjerenjima.
