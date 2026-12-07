# Karta provjere javnog paketa artefakata

Ovaj dokument povezuje poglavlja završne verzije magistarskog rada (11
poglavlja, Prilog A i Prilog B) s provjerljivim izvorima, evaluacijskim
bilježnicama i skriptama u javnom paketu artefakata. Za brzi pregled punih SQL
tekstova svih analiziranih upita i njihovih ključeva dostupan je glavni katalog
[`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md). LaTeX izvori
rukopisa, opcioni web klijent (`citracer-ui`) i interne razvojne bilješke nisu
dio javnog paketa.

## Veza poglavlja rada s modulima i dokazima

| Poglavlje i tema u radu | Izvori u javnom paketu |
| --- | --- |
| **Poglavlje 4:** Arhitektura Citracera, `citracer_pg`, FDW hvatanje i rekonstrukcija traga | [`citracer/extensions/citracer_pg/`](../citracer/extensions/citracer_pg/), [`citracer/src/citracer/`](../citracer/src/citracer/), [`citracer/schemas/`](../citracer/schemas/), [`citracer/tests/`](../citracer/tests/) |
| **Poglavlje 5:** Fizički obračun, poravnanje, diferencijalno poređenje i izvještaj od 11 redova | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`benchmarks/reprezentativni-sql/`](../benchmarks/reprezentativni-sql/README.md), [`dokazi/01-tehnicka-validacija/`](../dokazi/01-tehnicka-validacija/), [`dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| **Poglavlje 6:** Okruženje, nezavisna validacija (`nftables` i `pg_stat_database`), četverorežimski režijski trošak, dvojezgrena ćelija, stvarna transatlantska WAN replikacija i tri sheme | [`datasets/`](../datasets/README.md), [`infra/`](../infra/README.md), [`dokazi/08-revizija/`](../dokazi/08-revizija/README.md), [`dokazi/10-tpch-mreza/`](../dokazi/10-tpch-mreza/README.md), [`dokazi/11-dopunska-validacija/`](../dokazi/11-dopunska-validacija/README.md) (`live-validacija/e2-cetverorezimski-trosak/`, `cell-2vcpu-v1/`, `cell-2vcpu-wan-v1/`, `citracer-popravke-v1/` i `citracer-popravke-v2/`) |
| **Poglavlje 7:** Hijerarhijski makro-profil (`N0` do `N4`, šest porodica), skriveni regionalni rad (H4), glavna kampanja od 500 mjerenja i vođena dijagnoza | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`dokazi/02-h4-kompaktan-izlaz/`](../dokazi/02-h4-kompaktan-izlaz/), [`dokazi/03-h1-pokazatelji/`](../dokazi/03-h1-pokazatelji/), [`dokazi/08-revizija/rezultati/h4-pet-spajanja.csv`](../dokazi/08-revizija/rezultati/h4-pet-spajanja.csv), [`dokazi/12-makro-profil-i-prenos/h1-kampanja-500/`](../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/), [`dokazi/12-makro-profil-i-prenos/h1-mikro-panel/`](../dokazi/12-makro-profil-i-prenos/h1-mikro-panel/), [`evaluacija/01_h4_skriveni_rad.ipynb`](../evaluacija/01_h4_skriveni_rad.ipynb), [`evaluacija/02_h1_profil_omjera.ipynb`](../evaluacija/02_h1_profil_omjera.ipynb) |
| **Poglavlje 8:** Primjenjivost kroz stanja `S0` do `S5` (H3), WAN prenos na logističkoj shemi i skupu TPC-H te stvarna transatlantska replikacija | [`dokazi/05-h3-ponavljanje/`](../dokazi/05-h3-ponavljanje/), [`dokazi/09-tpch-prenos/`](../dokazi/09-tpch-prenos/README.md), [`dokazi/11-dopunska-validacija/cell-2vcpu-wan-v1/`](../dokazi/11-dopunska-validacija/cell-2vcpu-wan-v1/README.md), [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/), [`dokazi/12-makro-profil-i-prenos/h3-wan-prenos/`](../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/), [`benchmarks/prenos-logistika-v1/`](../benchmarks/prenos-logistika-v1/README.md), [`benchmarks/tpch-prenos/`](../benchmarks/tpch-prenos/README.md), [`evaluacija/04_h3_prenos_i_granice.ipynb`](../evaluacija/04_h3_prenos_i_granice.ipynb) |
| **Poglavlje 9:** Automatsko grupisanje (K-means i FCM, H2), mjera $I_{j,m}$ (RQ4), LOFO MSE i osjetljivost | [`dokazi/04-h2-grupisanje/`](../dokazi/04-h2-grupisanje/), [`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`dokazi/11-dopunska-validacija/offline-prijava/`](../dokazi/11-dopunska-validacija/offline-prijava/README.md), [`dokazi/11-dopunska-validacija/offline-osjetljivost/`](../dokazi/11-dopunska-validacija/offline-osjetljivost/), [`evaluacija/03_h2_prototipovi.ipynb`](../evaluacija/03_h2_prototipovi.ipynb) |
| **Poglavlje 10:** Vrednovanje hipoteza H1 do H4 i pitanja RQ1 do RQ4, AUROC tabela (1.180 putanja), praktična trijaža i granice valjanosti | [`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/README.md), [`dokazi/08-revizija/rezultati/h1-zakljucani-test.csv`](../dokazi/08-revizija/rezultati/h1-zakljucani-test.csv), [`dokazi/10-tpch-mreza/`](../dokazi/10-tpch-mreza/README.md) |
| **Prilozi A i B:** Prateći softverski artefakt i reprezentativni SQL obrasci | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`benchmarks/reprezentativni-sql/`](../benchmarks/reprezentativni-sql/README.md), [`PORIJEKLO_I_REPRODUKCIJA.md`](PORIJEKLO_I_REPRODUKCIJA.md) |

## Offline provjera iz svježeg klona

Za lokalnu provjeru potrebni su Python 3.11 ili noviji (`numpy`, `pandas`,
`matplotlib`, `Pillow`, `pytest`) te alat `uv` za testove infrastrukture. Sve
komande pokreću se iz korijena javnog paketa:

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

## Opciono pokretanje uživo

Za podizanje topologije od deset čvorova ili izolovane dvojezgrene ćelije
pomoću alata Terraform i Ansible, generisanje podataka (`citus-datagen`) i
kontrolisano dodavanje kašnjenja (`tc netem`) pogledati
[`infra/README.md`](../infra/README.md),
[`datasets/README.md`](../datasets/README.md),
[`benchmarks/README.md`](../benchmarks/README.md) i ulazni [`README.md`](../README.md).

## Kriptografski potpisi i zasebna arhiva sirovih tragova

Zbog ukupne veličine od **14,02 GiB** raspakovano (**5,4 GiB** zapakovana
arhiva `citracer-tragovi-i-podaci.zip`, `12.968` datoteka u sedam cjelina,
`SHA-256`: `488825c05e877d422568aa1afb0f7f388c422b6e1362cfb53b1c6e524d826752`),
sirovi paketi snimljenih tragova nisu uključeni u Git repozitorij, nego su
dostupni na zasebnom Google Drive linku:

- <https://drive.google.com/drive/folders/1U6DB_qThsw97P-MQaBANXLLtodc0xO3M?usp=drive_link>

Njihovi identiteti, veličine i `SHA-256` potpisi dokumentovani su u manifestu
[`archived-traces.json`](archived-traces.json) i vodiču
[`PORIJEKLO_I_REPRODUKCIJA.md`](PORIJEKLO_I_REPRODUKCIJA.md).
