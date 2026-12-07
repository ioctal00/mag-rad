# Dokazni paket `07-faza2-obuhvat` — Doprinos fizičkih grupa (RQ4) i namjenski spill-free benchmark obuhvata (8D vs 11D)

Ovaj paket dokumentuje završnu eksperimentalnu dopunu rada:
1. **Faza 1 (`faza1_offline/`):** ablacija 5 fizičkih grupa i kontrola jednakih grupnih težina (RQ4), analiza bez spilla (`S0`) i uz stalni spill (`S+`, uključujući varijantu bez svih spill koordinata `8D_no_spill`), empirijska dekompozicija pada `D1_dev Sep` (`27,43× → 7,92×`) i arhivska revizija FDW koordinata.
2. **Faza 2 (`protokol/` i `faza2_live/`):** zaključani protokol `v2.0-frozen`, zamrznuti `D1_dev` skaleri (`faza2_scalers_freeze.json`, bez refita i bez treniranja `11D` prototipova), odvojeni tehnički pilot (`56` stanja) i prospektivna spill-free TPC-H-inspirisana kampanja (**`168`** mjerenih izvršenja = `144` osnovnog panela `A–D` + `24` FDW-G5 kontrola, **`0`** privremenih upisa na disk, potpuna obnova svih 10 čvorova).

Sirove arhive (`168` glavnih + `56` pilotskih = `224` arhive, `354.2 MiB`) indeksirane su SHA-256 sumama u `faza2_live/FAZA2_TRACE_INDEX.csv`.

## Provjera integriteta

```sh
(cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS)
python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py
```
