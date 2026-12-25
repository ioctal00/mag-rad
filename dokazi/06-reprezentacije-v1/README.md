# Dokazni paket `06-reprezentacije-v1` (ujedinjeni protokol za H1, H2, H3 i L3)

Ovaj podpaket predstavlja aktivni, samostalni *source-of-truth* dokazni skup za
ujedinjenu evaluaciju Drugog dijela magistarskog rada (Poglavlja 5, 7, 9, 10,
11, 12, 13 i Prilog B.2/B.3), zasnovanu na proširenom koordinatorovom obračunu
privremenog upisa ($T_c = T_{c,\mathrm{outer}} + T_{c,\mathrm{internal}}$),
kompozicionoj reprezentaciji $P_{\mathrm{core}}$ (`8D`), zaključanim
protokolima i modelima (`v1.0-frozen` i `v1.1-zscore`), retrospektivnom prenosu
(`D2_retro_*`) te prospektivnoj live kampanji (`L1`--`L3`, 324 mjerena
izvršenja, 972 regionalne putanje).

Eksperimentalna faza je zatvorena: u ovom paketu nema naknadnog treniranja
`v1.2`, balansiranja trening skupa na `L1`--`L3` niti naknadnih promjena
kriterija hipoteza. Historijski paketi `dokazi/01-*` do `dokazi/05-*`,
`dokazi/SHA256SUMS`, `dokazi/MANIFEST.json` i `dokazi/verify_thesis_numbers.py`
ostaju u potpunosti netaknuti.

## Uloge paketa u `dokazi/`

| Paket | Uloga u konačnom rukopisu | Napomena o proširenom $T_c$ |
| --- | --- | --- |
| `01-tehnicka-validacija/` | **Aktivni izvor** za Dio 1 (Pogl. 6, Prilog B.1) | Nepogođeno |
| `02-h4-kompaktan-izlaz/` | **Aktivni izvor** za hipotezu H4 (Pogl. 8) | Nepogođeno |
| `03-h1-pokazatelji/` | **Historijska referenca** (eksplorativna H1 faza) | Pojedinačne sonde nepogođene; spojene skripte djelimično pogođene |
| `04-h2-grupisanje/` | **Historijska referenca** (eksplorativna H2 faza) | Direktno pogođeno starim `regional_plan`-only $T_c$ čitačem na `corpus`/`mixture` |
| `05-h3-ponavljanje/` | **Historijska referenca** (polazni H3 panel) | Sam `h3_panel` ima 0 unutrašnjeg spilla; ulazni tragovi su uključeni u `D2_retro_panel_h3_panel` |
| `06-reprezentacije-v1/` | **Aktivni izvor** za H1, H2, H3, L3 i prošireni $T_c$ | Svi offline (`3.947`) i live (`972`) putevi obračunati proširenim $T_c$ |

## Okruženje i porijeklo (`PROVENANCE.json`)

Tačan Git commit, grana, verzije Pythona i naučnih biblioteka (`Python 3.12.3`,
`numpy 1.26.4`, `scipy 1.11.4`, `pandas 3.0.2`), kontrolne sume zaključanih
protokola i modela te porijeklo svake uključene datoteke zabilježeni su u
[`PROVENANCE.json`](PROVENANCE.json).

## Struktura podpaketa

```text
dokazi/06-reprezentacije-v1/
├── README.md                              # Ovaj vodič i granica dvaju nivoa reprodukcije
├── PROVENANCE.json                        # Git commit, verzije zavisnosti, mapa porijekla
├── SHA256SUMS                             # SHA-256 kontrolne sume svih artefakata u 06-reprezentacije-v1/
├── verify_reprezentacije_v1.py            # Automatska provjera (samo Python 3 stdlib)
├── protokol/                              # Zaključani v1.0 + v1.1 protokoli i SHA-256 lockovi
├── inventar/                              # 1.962 offline izvršenja, 3.947 putanja, pair_manifest, regression_audit
├── modeli/                                # model_freeze.json (v1.0), model_freeze_v1_1_zscore.json (v1.1), learned_prototypes_k6.json
├── rezultati_offline/                     # H1, H2, H3 retro JSON-ovi, audit tabele i OFFLINE_RESULTS_SUMMARY.md
└── rezultati_live/                        # Prospektivni L1-L3 JSON, final_offline_audit.json, LIVE_RESULTS_SUMMARY.md,
                                           # LIVE_TRACE_INDEX.csv (324 main + 29 pilot arhiva) i operativni manifesti
```

## Dva nivoa provjere i reprodukcije

### Nivo 1: Verifikacija gotovih rezultata (potpuno offline, bez vanjskih arhiva)

Ovaj nivo koristi isključivo standardne alate (`sha256sum` i Python 3 standardnu
biblioteku, bez `numpy`/`scipy`/`pandas` i bez gigabajtnih arhiva tragova).
Provjerava integritet svih fajlova, zamrznutih protokola i modela te svaku
ključnu brojku u Poglavljima 5, 7, 9, 10, 11, 12, 13 i Prilogu B:

```sh
# 1. Provjera SHA-256 suma svih fajlova u ovom podpaketu
(cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS)

# 2. Provjera zamrznutih lock fajlova protokola i modela
(cd dokazi/06-reprezentacije-v1/protokol && sha256sum -c PROTOCOL_SHA256SUMS && sha256sum -c PROTOCOL_V1_1_SHA256SUMS)
(cd dokazi/06-reprezentacije-v1/modeli && sha256sum -c MODEL_FREEZE.sha256 && sha256sum -c MODEL_FREEZE_V1_1.sha256)

# 3. Programska provjera svih numeričkih tvrdnji novog istraživačkog dijela
python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py
```

### Nivo 2: Potpuna reprodukcija iz sirovih arhiva tragova

Potpuna ponovna izgradnja inventara, ponovno uklapanje `D1_dev` modela i
ponovno parsiranje `324 + 29` sirovih `capture.tar.gz` arhiva zahtijeva
naučne biblioteke iz [`PROVENANCE.json`](PROVENANCE.json) (`numpy`, `scipy`,
`pandas`) te prisustvo vanjskih arhiva izvan Gita:
- offline arhive (~2,5 GiB) indeksirane u `benchmarks/reprezentacije-v1/inventar/build_inventory.py`,
- `353` live `capture.tar.gz` arhive (`324` glavna + `29` pilot, ukupno `1,883 GiB`)
  smještene u `local/live-reprezentacije-v1/` i jednoznačno zaštićene SHA-256
  sumama u [`rezultati_live/LIVE_TRACE_INDEX.csv`](rezultati_live/LIVE_TRACE_INDEX.csv).

Komande za potpunu reprodukciju iz korijena repozitorija navedene su u polju
`reproducibility_levels.level_2_full_raw_reproduction.commands` u
[`PROVENANCE.json`](PROVENANCE.json).
