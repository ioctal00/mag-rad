# Karta provjere javnog paketa artefakata

Ovaj dokument povezuje poglavlja završne verzije magistarskog rada (11
poglavlja, Prilog A i Prilog B) s provjerljivim izvorima, evaluacijskim
bilježnicama i skriptama u javnom paketu artefakata. Za brzi pregled punih SQL
tekstova svih analiziranih upita i njihovih ključeva dostupan je glavni katalog
[`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md). LaTeX izvori
rukopisa, opcioni web klijent (`citracer-ui`) i interne razvojne bilješke nisu
dio javnog paketa.

## Izvori podataka po tabelama

Za numeraciju tabela u izdanju 2026.12.25 vrijedi isti raspored u verzijama
IEEE i APA. Kod primjera s više izvršenja medijan se računa tek nakon
obračuna svake pojedinačne mjere. Tabele koje uvode definicije ili
objedinjuju nalaze upućuju na izvore tih definicija i nalaza.

| Tabela | Šta se provjerava | Podaci i postupak |
| --- | --- | --- |
| 1–3 | Operatori, alati i srodni radovi | Pregled literature u poglavljima 2 i 3. Izvori se navode uz prikazane pristupe. |
| 4, 9 | Isti rezultat od 11 redova prije i poslije premještanja obrade | Red `regional-pushdown` u [pregledu parova](../dokazi/01-tehnicka-validacija/accounting-diff-closed-loop-v1/episode-summary.csv), [očitane mjere](../dokazi/01-tehnicka-validacija/accounting-diff-closed-loop-v1/evidence.json) i [SQL](../benchmarks/reprezentativni-sql/README.md). |
| 5 | Dodatno trajanje uz snimanje | [Uparene serije](../dokazi/11-dopunska-validacija/trosak-snimanja-v1/README.md) i [obračun](../evaluacija/osjetljivost/mjerenja.py) za [dopunjene redove](../evaluacija/osjetljivost/rezultati/trosak.csv). [Zaseban ogled s bazom bez ekstenzije](../dokazi/11-dopunska-validacija/live-validacija/e2-cetverorezimski-trosak/izvrsenja.csv) koristi drugu osnovicu. |
| 6 | Povezivanje, obračun, put zapisa i gubitak događaja | [Kontrolne probe](../dokazi/11-dopunska-validacija/validacija-tacnosti-probe/README.md), [mjerenja mreže](../dokazi/10-tpch-mreza/README.md), [ekstenzija](../citracer/extensions/citracer_pg/) i [obračun na koordinatoru](../citracer/tests/test_coordinator_spill_native.py). |
| 7, 8 | Promjena jednog uslova i obuhvat ogleda | [Katalog upita](../benchmarks/KATALOG-UPITA.md), [kampanja od 500 izvršenja](../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/profili.csv) i [podaci o putanjama](../evaluacija/podaci/putanje.csv). |
| 10 | Porodice fizičkih mjera | [Pravila obračuna](../citracer/src/citracer/analysis/) i [primjeri profila](../dokazi/12-makro-profil-i-prenos/h1-mikro-panel/sazetak.json). |
| 11 | Promjena memorijskog budžeta na GAC-u | [Šest izvršenja po regionima](../evaluacija/memorija-gac.csv) i [obračun medijana](../evaluacija/primjeri.py). [Opis izvora](../evaluacija/README.md) razdvaja pripremne podplanove i lokalne zadatke. |
| 12 | Broj dohvata, FDW čekanje i trajanje kod klijenta u 40 parova izvedbi | [Rasponi po paru](../evaluacija/h3-odgovori/stanja.csv) i [obračun iz pojedinačnih izvršenja](../evaluacija/h3-odgovori/provjeri.py). [Poređenja pri promjeni jednog uslova](../evaluacija/h3-odgovori/odgovori.csv) obuhvataju 30 ispitanih i četiri neispitana para stanja. |
| 13 | Promjena FDW čekanja pri dodatnih 60 ms | [Pojedinačna mjerenja](../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/runs-profile.csv) i [sažetak po izvedbi](../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/summary.json). |
| 14 | Osam koordinata | Funkcija `extract_feature_vector` u [izvornom postupku](../benchmarks/reprezentacije-v1/cjevovod/core_utils.py), prikaz `P_core_8D`. [Primjer iz Odjeljka 9.1](../evaluacija/primjeri.py) poredi dvije EU putanje s jednakim vektorima i različitim radnim čvorovima. |
| 15 | Dominantna grupa | [Primjer](../evaluacija/primjeri.py) koristi [fiksirane centre](../evaluacija/podaci/fiksirani_model.json) za opis cijele razvojne arhive. |
| 16 | Četiri mehanizma na jednoj EU putanji | [Ponovni obračun](../evaluacija/primjeri.py) izdvaja cijelu SQL familiju i uči grupe na ostalim familijama. Za tabelu se koriste očitanja, procjene i MSE uz robusno skaliranje (`median_iqr`). |
| 17 | MSE mješovitih putanja | [Obračun po familijama](../evaluacija/osjetljivost/ponovi.py) i [razlike grešaka](../evaluacija/osjetljivost/rezultati/h2.csv), uzorak `sve`. Dopunski se provjeravaju [stroži prag](../evaluacija/osjetljivost/README.md#mješovite-putanje-u-tabeli-17) i [izbor pokazatelja za H2](../evaluacija/osjetljivost/README.md#izbor-pokazatelja-za-h2). |
| 18 | Mjesto agregacije i raspodjela otprema u upitu LQ6 | [Izvršenja po granama](../evaluacija/osjetljivost/prenos-grane.csv) i [obračun za LQ6](../evaluacija/osjetljivost/README.md#isti-upit-uz-promjenu-mjesta-agregacije-raspodjele-i-memorije). Za svako izvršenje sabiraju se dohvati i veličine datoteka iz tri regiona. |
| 19 | Razlikovanje parova putanja | [Izbor parova i AUROC](../dokazi/08-revizija/h1.py) i [rezultati po prikazu](../dokazi/08-revizija/rezultati/h1-auroc.csv). |
| 20 | Uži i puni zbir upisa koordinatora na istim izvršenjima | [Ocjene i intervali](../evaluacija/osjetljivost/lokalni-planovi/ocjene.csv) uz robusno skaliranje, [ponovno učenje](../evaluacija/osjetljivost/lokalni-planovi/poredi.py) i [izbor redova za tabelu](../evaluacija/osjetljivost/README.md#tabela-20). |
| 21, 22 | Ocjene hipoteza i prijedlozi zahvata | Sinteza prethodnih tabela, [18 kontrolisanih parova za H4](../dokazi/02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/paired-results.csv) i [ishodi H3](../evaluacija/h3-odgovori/README.md). Učinke predloženog zahvata treba provjeriti u novom tragu. |
| 23 | Tri izvršenja Q04 s prenosom detalja | [Logistički panel](../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/runs-profile.csv), `L3`, `q04_detail`, `seq` 214, 230 i 242. [Popis tragova](../evaluacija/h3-odgovori/tragovi.csv) koristi ključ `panel + seq`. |
| 24, 25 | Izostavljanje pokazatelja i jedno različito obilježje u paru | [Ponovni obračun](../evaluacija/osjetljivost/ponovi.py), [izostavljanje](../evaluacija/osjetljivost/rezultati/izostavljanje.csv) i [AUROC po mehanizmu](../evaluacija/osjetljivost/rezultati/h1_mehanizmi.csv). |

Za sintetički ogled iz Tabele 21 koriste se [stanja S0 do S5](../evaluacija/h3-odgovori/README.md#šta-podaci-podržavaju).
[Pregled oba ogleda](../evaluacija/README.md#dva-sintetička-ogleda-za-h3) razdvaja tih 15 poređenja od ranijih 18 u bilježnici 04.

### Od snimka do rezultata uz tabele 12 i 17

Za odgovor na **RQ1** u [40 parova izvedbi](../evaluacija/h3-odgovori/stanja.csv)
kolone `seq_D` i `seq_P` povezuju detalje i regionalnu agregaciju s profilima
panela [S](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/runs-profile.csv),
[L](../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/runs-profile.csv)
i [W](../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/runs-profile.csv).
Za svako izvršenje faktor redukcije iznosi `W / Rg`, a udio FDW čekanja
`t_ost / t_kor`. U svih 40 parova prvi je veći, a drugi manji uz regionalnu
agregaciju. Do [snimka u arhivi](ARHIVA.md#gdje-pronaći-izvršenje) vodi
[popis tragova](../evaluacija/h3-odgovori/tragovi.csv) po oznaci panela i broju `seq`.

Za **očitanje bez grupisanja** u [tabeli putanja](../evaluacija/podaci/putanje.csv)
odaberite `skup = razvojni` i redove s barem dvije jedinice u posljednje četiri
kolone. Od ukupno 201 mješovite putanje uslov `3 < W / R_g ≤ 5` ispunjava
14 putanja iz jedne SQL familije (`events:corpus:user_value_topk`). Samo se na njima
razlikuju procjene agregacije uz ta dva [praga](../evaluacija/osjetljivost/rezultati/pragovi.csv).
U Tabeli 17 koristi se prag 5 i greška po familijama (`po_familiji`).

### Dopunski primjeri iz Poglavlja 9

[Širina ključa](../evaluacija/osjetljivost/sirina-kljuca.csv)
pokazuje kada se redoslijed ukupnih bajtova razlikuje od redoslijeda bajtova po redu.
[Logistički upiti LQ5 i LQ6](../evaluacija/osjetljivost/prenos-grane.csv) odvajaju
[učinke kolokacije, regionalne agregacije i smanjenja memorije radnih čvorova](../evaluacija/osjetljivost/README.md#isti-upit-uz-promjenu-mjesta-agregacije-raspodjele-i-memorije).

### Obuhvat TPC-H upita u Poglavlju 6

[Osnovni ogled](../dokazi/09-tpch-prenos/coverage.csv) ima po dva završena
izvršenja 16 upita. [Dnevnik pokušaja](../dokazi/09-tpch-prenos/runs.csv)
i [analiza greške pri ponovnom skeniranju](../benchmarks/tpch-prenos/README.md)
objašnjavaju zašto preostalih šest nije u tom skupu.

| Izvorni upiti | Ishod osnovnog ogleda | Zasebna provjera na SF=1 |
| --- | --- | --- |
| Q3 | Istek roka | [Dva potpuna traga uz duži rok](../dokazi/10-tpch-mreza/izvrsenja.csv) |
| Q2 i Q16 | Prekid procesa na GAC-u | [Potpuni tragovi poslije ispravki](../dokazi/11-dopunska-validacija/citracer-popravke-v1/rezultati.json) |
| Q17 i Q21 | Istek roka | [Preoblikovani SQL](../benchmarks/tpch-prenos/dopuna-sf1/izvrsenja.csv) daje referentne rezultate i potpune tragove. Izvorni Q17 uz duži rok vraća tačan rezultat uz nepotpun trag. |
| Q20 | Prekid procesa na GAC-u | Nakon ispravke izvorni upit dostiže rok. [Preoblikovani SQL](../benchmarks/tpch-prenos/dopuna-sf1/README.md) daje referentni rezultat uz potpun trag. |

## Postavke i verzije

U kloniranom repozitoriju `git rev-parse HEAD` daje tačnu reviziju, a
`git status --short` prikazuje lokalna odstupanja. Datumska oznaka paketa
je u [glavnom pregledu](../README.md). U preuzetoj ZIP kopiji nema Git historije.

Revizija paketa označava isporučeni kod. U vrijeme snimanja pojedinih
kampanja rekonstrukcija je bila drugačija. Za H3 se iz [oznaka particija](../evaluacija/h3-odgovori/particije.csv)
može provjeriti kako su sačuvani planovi naknadno povezani sa zadacima.
Za H1 i H2 [popis ponovljenih izvršenja](../evaluacija/osjetljivost/lokalni-planovi/izvrsenja.csv)
povezuje svaki izvorni trag s novim snimkom preko njihovih kontrolnih suma.

- [Regionalni `auto_explain`](../dokazi/README.md#regionalni-auto_explain)
  povezuje postavke po ogledima sa stanjem klastera i objašnjava zašto se
  prag pomoćne sesije razlikuje od praga za SQL upite.
- [Konfiguracija kontrolnih proba](../dokazi/11-dopunska-validacija/validacija-tacnosti-probe/README.md)
  opisuje PostgreSQL 18.4 i Citus 14.0.1. Postavke zavise od ogleda i uloge servera.
- [Sintetički panel](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/protocol.json)
  i [logistički panel](../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/protocol.json)
  koriste sjemena 20261205 i 20261208, `fetch_size = 1000` i na GAC-u
  `work_mem = 4MB`. [Stanje logističkog klastera prije mjerenja](../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/preflight.json)
  daje postavke po serveru.
- Svaki [profil generatora](../datasets/profiles/corpus/) ima svoje postavke.
  Na primjer, [geo-balanced](../datasets/profiles/corpus/geo-balanced.yml)
  koristi sjeme 42. Za [TPC-H](../benchmarks/tpch-prenos/PROTOKOL.md) glavni
  QGEN koristi 271828, a redoslijed izvršavanja 20261129.
  [Referentni rezultati](../dokazi/09-tpch-prenos/oracle.json) povezuju se
  s [izvršenjima](../dokazi/09-tpch-prenos/runs.csv) prema fazi i broju upita.
- Za K-means i FCM [početna sjemena](../benchmarks/reprezentacije-v1/cjevovod/core_utils.py)
  su 101 do 110. [Upute za ponovno učenje](../evaluacija/osjetljivost/README.md)
  navode postupak poređenja svih 13 izlaznih tabela.

## Veza poglavlja rada s modulima i dokazima

| Poglavlje i tema u radu | Izvori u javnom paketu |
| --- | --- |
| **Poglavlje 4:** Arhitektura Citracera, `citracer_pg`, FDW hvatanje i rekonstrukcija traga | [`citracer/extensions/citracer_pg/`](../citracer/extensions/citracer_pg/), [`citracer/src/citracer/`](../citracer/src/citracer/), [`citracer/schemas/`](../citracer/schemas/), [`citracer/tests/`](../citracer/tests/) |
| **Poglavlje 5:** Fizički obračun, poravnanje, diferencijalno poređenje i izvještaj od 11 redova | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`benchmarks/reprezentativni-sql/`](../benchmarks/reprezentativni-sql/README.md), [`dokazi/01-tehnicka-validacija/`](../dokazi/01-tehnicka-validacija/), [`dokazi/08-revizija/`](../dokazi/08-revizija/README.md) |
| **Poglavlje 6:** Okruženje, kalibracija hardvera i mreže (`tc netem` asimetrija), nezavisna validacija (`nftables`, `pg_stat_database`, izolacija sesija, ograničenje događaja, FDW čekanje), četverorežimski režijski trošak, zauzeće diska, dvojezgrena ćelija, stvarna transatlantska WAN replikacija i tri sheme | [`datasets/`](../datasets/README.md), [`infra/`](../infra/README.md), [`dokazi/08-revizija/`](../dokazi/08-revizija/README.md), [`dokazi/10-tpch-mreza/`](../dokazi/10-tpch-mreza/README.md), [`dokazi/11-dopunska-validacija/`](../dokazi/11-dopunska-validacija/README.md) (`live-validacija/e2-cetverorezimski-trosak/`, `validacija-tacnosti-probe/`, `cell-2vcpu-v1/`, `cell-2vcpu-wan-v1/`, `citracer-popravke-v1/` i `citracer-popravke-v2/`), [`dokazi/12-makro-profil-i-prenos/kalibracija-okruzenja/`](../dokazi/12-makro-profil-i-prenos/kalibracija-okruzenja/README.md), [`dokazi/12-makro-profil-i-prenos/h1-kampanja-500/fdw-kasnjenje-reziduali.csv`](../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/fdw-kasnjenje-reziduali.csv), [`dokazi/12-makro-profil-i-prenos/zauzece-diska-citracer/`](../dokazi/12-makro-profil-i-prenos/zauzece-diska-citracer/README.md) |
| **Poglavlje 7:** Hijerarhijski makro-profil (`N0` do `N4`, šest porodica), skriveni regionalni rad (H4), glavna kampanja od 500 mjerenja i vođena dijagnoza | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`dokazi/02-h4-kompaktan-izlaz/`](../dokazi/02-h4-kompaktan-izlaz/), [`dokazi/03-h1-pokazatelji/`](../dokazi/03-h1-pokazatelji/), [`dokazi/08-revizija/rezultati/h4-pet-spajanja.csv`](../dokazi/08-revizija/rezultati/h4-pet-spajanja.csv), [`dokazi/12-makro-profil-i-prenos/h1-kampanja-500/`](../dokazi/12-makro-profil-i-prenos/h1-kampanja-500/), [`dokazi/12-makro-profil-i-prenos/h1-mikro-panel/`](../dokazi/12-makro-profil-i-prenos/h1-mikro-panel/), [`evaluacija/01_h4_skriveni_rad.ipynb`](../evaluacija/01_h4_skriveni_rad.ipynb), [`evaluacija/02_h1_profil_omjera.ipynb`](../evaluacija/02_h1_profil_omjera.ipynb) |
| **Poglavlje 8:** Primjenjivost kroz stanja `S0` do `S5` (H3), WAN prenos i faktorski ogled na logističkoj shemi i skupu TPC-H te stvarna transatlantska replikacija | [Obračun režima](../evaluacija/h3-odgovori/provjeri.py), [`dokazi/09-tpch-prenos/`](../dokazi/09-tpch-prenos/README.md), [`dokazi/11-dopunska-validacija/cell-2vcpu-wan-v1/`](../dokazi/11-dopunska-validacija/cell-2vcpu-wan-v1/README.md), [`dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/`](../dokazi/12-makro-profil-i-prenos/h3-makro-panel-s0-s5/), [`dokazi/12-makro-profil-i-prenos/h3-wan-prenos/`](../dokazi/12-makro-profil-i-prenos/h3-wan-prenos/), [`dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/`](../dokazi/12-makro-profil-i-prenos/h3-logistika-faktorski/README.md), [`benchmarks/prenos-logistika-v1/`](../benchmarks/prenos-logistika-v1/README.md), [`benchmarks/tpch-prenos/`](../benchmarks/tpch-prenos/README.md), [`evaluacija/04_h3_prenos_i_granice.ipynb`](../evaluacija/04_h3_prenos_i_granice.ipynb) |
| **Poglavlje 9:** Automatsko grupisanje (K-means i FCM, H2), doprinos pokazatelja (RQ4), LOFO MSE i osjetljivost | [`dokazi/04-h2-grupisanje/`](../dokazi/04-h2-grupisanje/), [`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`dokazi/11-dopunska-validacija/offline-prijava/`](../dokazi/11-dopunska-validacija/offline-prijava/README.md), [`dokazi/11-dopunska-validacija/offline-osjetljivost/`](../dokazi/11-dopunska-validacija/offline-osjetljivost/), [`evaluacija/03_h2_prototipovi.ipynb`](../evaluacija/03_h2_prototipovi.ipynb) |
| **Poglavlje 10:** Vrednovanje hipoteza H1 do H4 i pitanja RQ1 do RQ4, AUROC (661 putanja u parovima iz arhive od 1.180), praktična trijaža i granice valjanosti | [`dokazi/06-reprezentacije-v1/`](../dokazi/06-reprezentacije-v1/README.md), [`dokazi/07-faza2-obuhvat/`](../dokazi/07-faza2-obuhvat/README.md), [`dokazi/08-revizija/rezultati/h1-zakljucani-test.csv`](../dokazi/08-revizija/rezultati/h1-zakljucani-test.csv), [`dokazi/10-tpch-mreza/`](../dokazi/10-tpch-mreza/README.md) |
| **Prilozi A i B:** Prateći softverski artefakt i reprezentativni SQL obrasci | [`benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md), [`benchmarks/reprezentativni-sql/`](../benchmarks/reprezentativni-sql/README.md), [`PORIJEKLO_I_REPRODUKCIJA.md`](PORIJEKLO_I_REPRODUKCIJA.md) |

## Offline provjera iz svježeg klona

Za ponavljanje obračuna i bilježnica korišteni su CPython 3.12.3,
NumPy 1.26.4, pandas 3.0.2, Matplotlib 3.10.9, Pillow 12.2.0 i PyYAML 6.0.1.
Za testove Citracera korišteni su pytest 7.4.4 i jsonschema 4.10.3.
[Tačne verzije paketa](../evaluacija/requirements.txt) mogu se instalirati u
prazno Python okruženje naredbom `python3 -m pip install -r evaluacija/requirements.txt`.
Generator ima
[zasebne zavisnosti](../datasets/citus-datagen/pyproject.toml), a
infrastrukturni testovi koriste alat `uv`. Iz korijena javnog paketa
mogu se pokrenuti sljedeće provjere.

```sh
# 1. Kontrolne sume izvornih tabela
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

# 3. Četiri evaluacijske bilježnice (126 provjera bez Jupytera)
(cd evaluacija/podaci && sha256sum -c SHA256SUMS)
python3 evaluacija/pokreni_evaluaciju.py --provjeri
python3 evaluacija/h3-odgovori/provjeri.py
python3 evaluacija/osjetljivost/provjeri.py
python3 evaluacija/primjeri.py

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

## Od tabela do snimljenih izvršenja

[Vodič za arhivu](ARHIVA.md) povezuje upite, izvorna mjerenja i ponovljena
izvršenja. Za Tabele 12 i 23 važna je cjelina 07 s logističkim panelom H3.
Za Tabelu 20 u cjelini 08 nalaze se izvorna izvršenja, a u cjelini 07 njihova
ponavljanja. Oba obračuna u tabeli koriste iste ponovljene snimke.

[Manifest odabranih tragova](archived-traces.json) izdvaja 22 referentna
primjera. [Pregled porijekla](PORIJEKLO_I_REPRODUKCIJA.md) povezuje ih
s ostalim eksperimentalnim skupovima.
