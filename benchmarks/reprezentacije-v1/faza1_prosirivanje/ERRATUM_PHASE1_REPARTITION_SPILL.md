# Erratum — Tačan sastav repartition i mješovitih putanja u `D1_dev`

Ovaj dokument služi kao odvojena činjenična ispravka uz zaključani izvještaj [`PHASE1_OFFLINE_REPORT.md`](PHASE1_OFFLINE_REPORT.md) (Odjeljak 1.3, tačka 2, linija 54). Izvorni dokument namjerno ostaje neizmijenjen jer je zaštićen pred-kampanjskim kriptografskim manifestom [`FAZA2_PROTOCOL_SHA256SUMS`](FAZA2_PROTOCOL_SHA256SUMS) i kontrolnim sumama paketa `dokazi/07-faza2-obuhvat/SHA256SUMS`.

## Ispravljena formulacija

* **Ranija opaska (`PHASE1_OFFLINE_REPORT.md`, Odjeljak 1.3, tačka 2, linija 54):** navela je da repartition u razvojnom skupu `D1_dev` „uvijek dolazi uz dvostruki spill".
* **Tačan obračun nad razvojnim inventarom (`dokazi/06-reprezentacije-v1/inventar/path_inventory.csv`, $n = 1.180$ podobnih putanja u `D1_dev`):**
  * Svih **74 od 74** putanja sa repartition razmjenom ima **regionalni privremeni upis** ($T_c > 0$).
  * Od njih, **70 od 74** ima **oba privremena upisa** ($T_w > 0$ i $T_c > 0$), dok preostale **4** putanje imaju regionalni upis bez upisa na workerima.
  * Među svim **201** mješovitim putanjama u `D1_dev` (najmanje dvije aktivne od četiri binarne osobine), svih **201 od 201** ima barem jedan privremeni upis na disk, od čega **155** ima istovremeni upis i na workerima i na regionalnom koordinatoru.

Ova korekcija ne mijenja nijedan numerički rezultat u `phase1_results.json`, `prefreeze_audits.json` ni `faza2_results.json`, a precizno određuje domet primarnog H2 testa u rukopisu (Poglavlje 10).
