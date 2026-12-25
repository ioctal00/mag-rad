# Dokazni paket magistarskog rada (`dokazi/`)

Ovaj direktorij predstavlja samostalni, prenosivi paket izvornih eksperimentalnih
podataka za magistarski rad. Namijenjen je mentoru, komisiji i svakom čitaocu
koji želi direktno provjeriti protokole, tabele, sažetke i numeričke tvrdnje iz
rada bez pokretanja distribuiranog klastera i bez preuzimanja zasebne arhive
sirovih snimaka tragova. Za brzi pregled punih SQL tekstova svih analiziranih
upita dostupan je katalog [`../benchmarks/KATALOG-UPITA.md`](../benchmarks/KATALOG-UPITA.md),
a [pregled po poglavljima i tabelama](../provenance/README-paket-provjere.md)
povezuje tabele u radu s njihovim izvorima. U starijim opisima ogleda brojevi
poglavlja, slika i tabela odnose se na tadašnju verziju rukopisa.

## Aktivne cjeline i uloga pojedinih paketa

Dokazni paket ne sadrži privatne ključeve, lozinke ni lokalne pristupne podatke,
a organizovan je u četiri hronološki povezane cjeline:

1. **Izvorni zaključani paket (`01` do `05`, 168 datoteka, oko 5,6 MiB)**
   zaštićen je neizmijenjenim kontrolnim sumama u datotekama
   [`SHA256SUMS`](SHA256SUMS) i [`MANIFEST.json`](MANIFEST.json). Paketi
   `01-tehnicka-validacija/` (Poglavlje 6) i `02-h4-kompaktan-izlaz/` (H4,
   Poglavlje 7) ostaju aktivni izvori istine konačnog rada. U paketu
   `05-h3-ponavljanje/h3-controlled-panel-v2/` fizičke kolone
   (`same_operators`, `same_reduction` i `normalized_flow_stable` u datoteci
   `main-results/physical-comparisons.csv`) te protokol (`protocol.json`, uz
   potvrđenih `0 B` unutrašnjeg privremenog upisa koordinatora $T_c$) koriste se u
   [dopunskoj provjeri iz bilježnice 04](../evaluacija/04_h3_prenos_i_granice.ipynb).
   Tih 18 poređenja pripada ranijem ogledu. Za 15 poređenja iz Poglavlja 8
   koriste se [stanja S0 do S5](12-makro-profil-i-prenos/h3-makro-panel-s0-s5/)
   i [planovi povezani po particijama](../evaluacija/h3-odgovori/particije.csv).
   Historijska binarna kolona
   `repartition_present` u paketu `05` za familiju `repartition_join` nije
   mjerodavna, nego je zamijenjena tačnim očitavanjem u datoteci
   `06-reprezentacije-v1/inventar/path_inventory.csv` bez diranja zaključanih
   datoteka. Paketi `03-h1-pokazatelji/`, `04-h2-grupisanje/` te raniji 4D
   modeli i preostali potpaketi u `05-h3-ponavljanje/` ostaju netaknuta
   historijska referenca rane istraživačke faze.
2. **Aktivni paket ujedinjenog protokola i obuhvata (`06` i `07`):**
   - [`06-reprezentacije-v1/`](06-reprezentacije-v1/README.md) sa sopstvenim
     datotekama [`SHA256SUMS`](06-reprezentacije-v1/SHA256SUMS),
     [`PROVENANCE.json`](06-reprezentacije-v1/PROVENANCE.json) i skriptom
     [`verify_reprezentacije_v1.py`](06-reprezentacije-v1/verify_reprezentacije_v1.py)
     predstavlja aktivni izvor istine za ujedinjeni protokol (prošireni $T_c$,
     kompozicioni profil $P_{\mathrm{core}}$ u 8D obliku, fiksirani modeli
     `v1.0-frozen` i `v1.1-zscore`, offline evaluacija nad skupovima `D1_dev` i
     `D2_retro_*` te prospektivna kampanja od `L1` do `L3` sa 324 izvršenja).
     Skup `D2_retro_panel_h3_panel` ponovo obrađuje iste sirove tragove iz
     paketa `05-h3-ponavljanje/h3-controlled-panel-v2/`, pa ta dva paketa u tom
     dijelu ne predstavljaju dva nezavisna mjerenja.
   - [`07-faza2-obuhvat/`](07-faza2-obuhvat/README.md) sa sopstvenim datotekama
     [`SHA256SUMS`](07-faza2-obuhvat/SHA256SUMS),
     [`PROVENANCE.json`](07-faza2-obuhvat/PROVENANCE.json) i skriptom
     [`verify_faza2_obuhvat.py`](07-faza2-obuhvat/verify_faza2_obuhvat.py)
     sadrži RQ4 ablaciju pet fizičkih grupa, kontrolu jednakih grupnih težina,
     analize bez privremenog upisa (`S0`) i uz stalni privremeni upis (`S+` bez
     koordinata upisa), empirijsku dekompoziciju parova `D1_dev P2` te namjensku
     prospektivnu kampanju bez privremenog upisa inspirisanu skupom TPC-H (168
     mjerenih izvršenja, nula privremenih upisa na disk i poređenje `8D` naspram
     `11D-BRg`). Uz zaključani izvještaj `PHASE1_OFFLINE_REPORT.md`, čiji se
     sadržaj ne mijenja radi očuvanja `SHA-256` integriteta, priložena je
     odvojena činjenična ispravka sastava repartition putanja (svih 74 s
     regionalnim upisom i 70 od 74 s oba privremena upisa) u datoteci
     [`../benchmarks/reprezentacije-v1/faza1_prosirivanje/ERRATUM_PHASE1_REPARTITION_SPILL.md`](../benchmarks/reprezentacije-v1/faza1_prosirivanje/ERRATUM_PHASE1_REPARTITION_SPILL.md).
3. **Revizija analiza i vanjska provjera na skupu TPC-H (`08` do `10`):**
   - [`08-revizija/`](08-revizija/README.md) sadrži ispravku razvojnog H1 testa,
     analize sastava skupa `D1_dev` i prenosa, provjeru fizičkih mjera i upareno
     mjerenje režijskog troška na referentnom klasteru.
   - [`09-tpch-prenos/`](09-tpch-prenos/README.md) obuhvata prospektivno
     poređenje modela na standardnim TPC-H `SF=1` upitima i prenosivi obračun
     iz izmjerenih putanja.
   - [`10-tpch-mreza/`](10-tpch-mreza/README.md) sadrži produžena trajanja
     sporih TPC-H upita i jednosekundni mrežni promet (`nftables`) na vezama
     među workerima, regionalnim koordinatorima i GAC-om. Padovi PostgreSQL
     procesa zabilježeni u ranom TPC-H prolazu povezani su s dvostrukom
     registracijom iste FDW grane u Citraceru, a identitet ispravljene
     biblioteke, ishodi provjere i obuhvat tragova zabilježeni su u dokumentu
     [`../benchmarks/tpch-prenos/README.md#provjera-popravke-fdw-instrumentacije`](../benchmarks/tpch-prenos/README.md#provjera-popravke-fdw-instrumentacije).
4. **Dopunska validacija i prospektivni paneli makro-profila (`11` i `12`):**
   - [`11-dopunska-validacija/`](11-dopunska-validacija/README.md) donosi
     četverorežimski režijski trošak, dopunsku studiju trajne materijalizacije,
     offline izračun mjere $I_{j,m}$ i indeksa valjanosti klastera (Silhouette,
     FPC i Xie-Beni) za Poglavlje 9, offline kontrole osjetljivosti, verifikacije
     Citracer ispravki te kontrolu na dvojezgrenoj ćeliji (`cell-2vcpu-v1`), uz
     vlastiti manifest `SHA256SUMS`.
   - [`12-makro-profil-i-prenos/`](12-makro-profil-i-prenos/README.md) objedinjuje
     kompaktne verifikovane sažetke glavne kampanje od 500 mjerenja i vođene
     dijagnoze iz Poglavlja 7, prospektivnog panela stanja `S0` do `S5` te
     kampanje WAN prenosa od 42 traga iz Poglavlja 8, uz vlastiti `SHA256SUMS`.

### Regionalni `auto_explain`

U ogledima iz poglavlja 7 do 10 na osnovnom klasteru trajanja obuhvataju i
rad regionalnog modula `auto_explain`. U [arhivi tragova](../provenance/ARHIVA.md)
postavka `session_preload_libraries` pokazuje na kojim se čvorovima modul
automatski učitavao. Na regionalnim čvorovima učitavao se u obje izvedbe
svakog [para za H4](02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/trace-index.csv),
u svih
[500 izvršenja za makro-profil](12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv),
u [378 mjerenja za H3](../evaluacija/h3-odgovori/tragovi.csv) i pri prikupljanju
[razvojnih putanja za H1 i H2](../evaluacija/podaci/putanje.csv).

**Prag zapisivanja zavisi od sesije.** Prema
[stanju klastera od 25. novembra](07-faza2-obuhvat/faza2_live/before_cluster_state.json#L46-L60)
uloga `postgres` u bazi `app` imala je na svih devet regionalnih čvorova
postavku `auto_explain.log_min_duration=0`.
[FDW se spajao pod tom ulogom](11-dopunska-validacija/live-validacija/README.md#početno-stanje-klastera),
pa je [zapisivanje planova](https://www.postgresql.org/docs/18/auto-explain.html)
bilo uključeno bez obzira na trajanje upita.
[Kolektor](../citracer/src/citracer/agent/collectors.py#L1045-L1049) ga
isključuje u vlastitoj pomoćnoj sesiji za čitanje postavki. Otuda u
snimku postavki vrijednost `-1` s izvorom `client`.

Regionalno zapisivanje planova bilo je isključeno na
[dvojezgrenom](11-dopunska-validacija/cell-2vcpu-v1/rezultati.json#L12) i
[transatlantskom kontrolnom klasteru](11-dopunska-validacija/cell-2vcpu-wan-v1/),
u [oba ogleda troška iz Odjeljka 6.2.2](11-dopunska-validacija/README.md#dvije-osnovice-za-trošak-snimanja)
i u [ponovljenim izvršenjima za lokalne planove](../evaluacija/osjetljivost/lokalni-planovi/).

U ranijim [polaznim mjerenjima](../benchmarks/baseline/README.md#glavni-sql-rezultat)
medijan trajanja uz učitani neaktivni Citracer i regionalni `auto_explain`
bio je za 60 do 106 ms veći na tri kraća upita nego bez dodatne dijagnostike.
Pri nekolociranom spajanju nije bilo porasta. Iz tog poređenja ne može se
izdvojiti trošak samog modula.

## Struktura paketa

```text
dokazi/
├── README.md                           # Pregled paketa i uloge aktivnih i historijskih cjelina
├── MANIFEST.json                       # Popis izvornih 168 datoteka (01 do 05), netaknut
├── SHA256SUMS                          # Kontrolne sume izvornih 168 datoteka (01 do 05), netaknut
├── verify_thesis_numbers.py            # Provjera integriteta (01 do 12) i ključnih brojeva iz rada
├── 01-tehnicka-validacija/             # AKTIVNI IZVOR (Poglavlje 6)
├── 02-h4-kompaktan-izlaz/              # AKTIVNI IZVOR (Poglavlje 7, H4)
├── 03-h1-pokazatelji/                  # HISTORIJSKA REFERENCA (rana istražna H1 faza)
├── 04-h2-grupisanje/                   # HISTORIJSKA REFERENCA (rana istražna H2 faza)
├── 05-h3-ponavljanje/                  # DOPUNSKI OGLED (18 poređenja u bilježnici 04)
├── 06-reprezentacije-v1/               # AKTIVNI IZVOR (Poglavlja 5, 7, 8, 9 i 10)
├── 07-faza2-obuhvat/                   # AKTIVNI IZVOR (RQ4 ablacija, S0 i S+, kampanja bez upisa: Poglavlja 7, 9 i 10)
├── 08-revizija/                        # AKTIVNI IZVOR (Poglavlja 6, 7 i 10: revidirani H1 parovi i upareni trošak)
├── 09-tpch-prenos/                     # AKTIVNI IZVOR (Poglavlja 6, 8 i 10: TPC-H SF=1 prenos i obuhvat)
├── 10-tpch-mreza/                      # AKTIVNI IZVOR (Poglavlja 6, 8 i 10: TPC-H SF=1 trajanja i mrežni promet)
├── 11-dopunska-validacija/             # AKTIVNI IZVOR (Poglavlja 6, 7, 9 i 10: 4-režimski trošak, 2-vCPU ćelija, I_{j,m}, osjetljivost)
└── 12-makro-profil-i-prenos/           # AKTIVNI IZVOR (Poglavlja 7 i 8: 500 mjerenja, kontrolni ogledi, S0 do S5 i WAN prenos)
```

## Brza provjera integriteta i brojeva

Sve provjere Nivoa 1 (verifikacija gotovih rezultata) izvršavaju se potpuno
offline i oslanjaju se isključivo na standardne alate (`sha256sum` i Python 3
bez vanjskih biblioteka):

```sh
# 1. Provjera SHA-256 integriteta izvornih 168 datoteka (01 do 05)
(cd dokazi && sha256sum -c SHA256SUMS)
python3 dokazi/verify_thesis_numbers.py

# 2. Provjera SHA-256 integriteta i brojeva aktivnog paketa (06-reprezentacije-v1)
(cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS)
python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py

# 3. Provjera SHA-256 integriteta i brojeva paketa obuhvata (07-faza2-obuhvat)
(cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS)
python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py

# 4. Provjera revizije, TPC-H prenosa i mrežnih mjerenja (08 do 10)
python3 dokazi/08-revizija/ponovi.py
python3 dokazi/09-tpch-prenos/provjeri.py
python3 dokazi/10-tpch-mreza/provjeri.py --prenos dokazi/09-tpch-prenos

# 5. Provjera SHA-256 integriteta dopunske validacije i prospektivnih panela (11 i 12)
(cd dokazi/11-dopunska-validacija && sha256sum -c SHA256SUMS)
(cd dokazi/12-makro-profil-i-prenos && sha256sum -c SHA256SUMS)
```

Za Nivo 2 (potpunu rekonstrukciju iz zasebne arhive sirovih tragova izvan Git
repozitorija) pogledati [`06-reprezentacije-v1/README.md`](06-reprezentacije-v1/README.md),
[`06-reprezentacije-v1/PROVENANCE.json`](06-reprezentacije-v1/PROVENANCE.json) i
[`../provenance/PORIJEKLO_I_REPRODUKCIJA.md`](../provenance/PORIJEKLO_I_REPRODUKCIJA.md).

Rječnik opisnih naziva iz rada i internih kodova paketa, puni `SHA-256` potpisi
fiksiranih modela i protokola, uslovni pokazatelji, sekundarne kontrole
osjetljivosti i kvantitativna revizija definicije $T_c$ objedinjeni su u
dokumentu [`../provenance/PORIJEKLO_I_REPRODUKCIJA.md`](../provenance/PORIJEKLO_I_REPRODUKCIJA.md).

## Mapa poglavlja rada i izvornih dokaza

| Poglavlje rada | Predmet evaluacije | Izvorni paket u `dokazi/` | Ključne datoteke |
| --- | --- | --- | --- |
| Poglavlje 5 i Prilog B | Fizički obračun, lokalizacija promjena i zatvorena petlja obračuna | `01-tehnicka-validacija/diff-localization-v1/`, `01-tehnicka-validacija/accounting-diff-closed-loop-v1/` | `live-baseline-v1/summary.json`, `baseline-v3/summary.json`, `episode-summary.csv` |
| Poglavlje 6 | Poređenje s nativnim PostgreSQL i Citus izvorima (svih 66 provjera) | `01-tehnicka-validacija/native-source-comparison-v3/` | `summary.json`, `comparisons.csv`, `verification.json` |
| Poglavlje 6 (Odjeljak 6.2.2) | Trošak snimanja na četiri upita u tri uslova (192 mjerena izvršenja) i dopunski parovi za upite 3 i 4 | `11-dopunska-validacija/trosak-snimanja-v1/` | `izvrsenja.csv`, `rezultati.csv`, `dopunski-parovi/`, `PROTOKOL.md` |
| Poglavlje 6 (Odjeljak 6.2.2) | Porast medijana prema bazi bez Citracera, 12,9% za FDW tok i 11,0% za obradu na GAC-u | [Ogled s četiri načina rada](11-dopunska-validacija/live-validacija/e2-cetverorezimski-trosak/) | `izvrsenja.csv`, `sazetak.json` (`full vs vanilla`) |
| Poglavlje 6 | Raniji panel režijskog troška Citracera (`−1,9%` do `+10,9%`, `pgbench`, 50 offline paketa) | `01-tehnicka-validacija/overhead-panel-v2/` | `sql-panel/summary.json`, `gac-pgbench-confirm/summary.json`, `offline-50-bundles.csv` |
| Poglavlje 6 i Poglavlje 7 | Četverorežimski i upareni režijski trošak, dvojezgrena ćelija i provjere ispravki Citracera | `08-revizija/`, `11-dopunska-validacija/live-validacija/e2-cetverorezimski-trosak/`, `11-dopunska-validacija/cell-2vcpu-v1/`, `11-dopunska-validacija/citracer-popravke-v1/`, `11-dopunska-validacija/citracer-popravke-v2/` | `trosak-novi-sazetak.csv`, `sazetak.json`, `rezultati.json` |
| Poglavlje 6, Poglavlje 8 i Poglavlje 10 | Prenos na skupu TPC-H `SF=1`, mrežni promet (`nftables`) i granice potpunosti | `09-tpch-prenos/`, `10-tpch-mreza/` | `coverage.csv`, `izvrsenja.csv`, `citracer-mjere.csv`, `veze.csv` |
| Poglavlje 7 (H4 i H1) | 18 parova skrivenog rada (5 spajanja i 13 shardova), kampanja od 500 mjerenja i pojedinačni kontrolni ogledi | `02-h4-kompaktan-izlaz/h4-existing-evidence-v1/`, `08-revizija/`, `12-makro-profil-i-prenos/h1-kampanja-500/`, `12-makro-profil-i-prenos/h1-mikro-panel/` | `protocol.json`, `paired-results.csv`, `profili.csv`, `tabele.md` |
| Poglavlje 8 (H3) | Stanja S0 do S5, logistička shema i WAN prenos | [Protokoli i profili](12-makro-profil-i-prenos/), [obračun H3](../evaluacija/h3-odgovori/README.md) | `runs-profile.csv`, `particije.csv`, `stanja.csv` |
| Poglavlje 9 i Poglavlje 10 (H2, RQ4 i vrednovanje) | Ujedinjeni 8D i 11D protokol, fiksirani modeli (`v1.0` i `v1.1`), kampanje od `L1` do `L3`, kampanja bez privremenog upisa, mjera $I_{j,m}$ i osjetljivost | `06-reprezentacije-v1/`, `07-faza2-obuhvat/`, `08-revizija/`, `11-dopunska-validacija/offline-prijava/`, `11-dopunska-validacija/offline-osjetljivost/` | `path_inventory.csv`, `model_freeze_v1_1_zscore.json`, `faza2_results.json`, `vaznost_I_jm_matrica.csv` |
| Poglavlje 10 (dopunska studija) | Studija trajne materijalizacije (72 traga pri 0 i 60 ms WAN kašnjenja) | `11-dopunska-validacija/live-validacija/e1-materijalizacija/` | `sazetak.csv`, `izvrsenja.csv`, `isplativost.json` |
| Arhiva polaznih mjerenja | Raniji polazni paneli režijskog troška i načina prikupljanja | `01-tehnicka-validacija/collector-clean-baseline-v1/`, `01-tehnicka-validacija/collector-fdw-overhead-followup-v1/`, `01-tehnicka-validacija/collection-modes-v1/` | `summary.json`, `pairs.csv`, `summary.csv`, `PROTOCOL.md` |
| Historijska arhiva H1 i H2 | Rane istražne H1 sonde i rani 6D i 4D modeli grupisanja | `03-h1-pokazatelji/`, `04-h2-grupisanje/` | `tables/`, `results/summary.json`, `sweep.csv`, `h2_scores.csv` |

## Zasebna arhiva sirovih tragova

Sirovi paketi snimljenih SQL tragova (`captures/`, `raw/` i prateće arhive
kampanja, ukupno oko 13,9 GiB) zbog veličine nisu uključeni u Git repozitorij,
nego su dostupni kao zasebna eksterna arhiva. Svaki takav skup jednoznačno je
povezan s ovim paketom putem indeksnih tabela `TRACE_INDEX.csv`,
`trace-index.csv`, `manifest.json`, `provenance.json` i centralnog manifesta
[`../provenance/archived-traces.json`](../provenance/archived-traces.json), koji
čuvaju identitete snimaka i njihove `SHA-256` kontrolne sume.
