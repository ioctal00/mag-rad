# Audit i optimizacija zauzeća diska sistema Citracer (`zauzece-diska-citracer`)

Ovaj paket dokumentuje longitudinalni audit zauzeća diska na klasteru (`1.389` zadržanih izvršenja = `33,64 GB` na kontroleru `eu-analytics-1`) te upareno živo mjerenje *prije i poslije* optimizacije skladištenja (5 reprezentativnih SQL profila $\times$ 2 ponavljanja = 10 izvršenja po režimu).

## Ključni nalazi
- **DB čvorovi (`citracer_pg` + `citracer-agent`):** neto prirast diska kroz svih 7 čvorova iznosi **0 B** u normalnom radu (aktivni spool ostaje `24–456 kB`), a pri prekidu rada agenta ekstenzija primjenjuje tri tvrde zaštite (`spool_max_bytes = 512 MiB`, `spool_max_files = 16.384`, `spool_min_free_bytes = 256 MiB` preko `statvfs`) dok agent automatski čisti istekle sesije.
- **Kontroler (`citracer-server`):** neoptimizovano skladištenje unosilo je uvećanje od `36×–45×` (`18,98–105,06 MB` po snimku) usljed 15 dupliranih nekompresovanih `views/*.json` datoteka (uključujući punu kopiju `trace-document.json`), nekompresovanog JSON zapisa i zadržanih sirovih `capture/nodes/` datoteka bez kvote zadržavanja.
- **Učinak optimizacije:** uklanjanje dupliranih pogleda (on-demand projekcija uz zadržan `views/summary.json`), transparentna gzip kompresija (`level=3`) za `trace-document.json.gz` i `collector-bundle.json.gz`, uklanjanje sirovih čvorskih datoteka nakon verifikovanog sklapanja te konfigurabilna politika retencije (`max_stored_runs`, `max_store_bytes`, TTL, `min_free_bytes`) smanjili su zauzeće na **`0,71–3,66 MB`** (**`26,7×–29,9×` manje, `−96,3%` do `−96,7%`**; za upit sa 125.000 izlaznih redova `19,90 → 1,76 MB`, od čega `1,06 MB` čini `result.csv` koji se može izostaviti streaming načinom rada) uz **37% brže** izvršenje cijelog 10-run benchmarka (`115 s → 73 s`).

## Širi uzorak (15. 12. 2026.)
Pet profila iznad premalo je za opštu tvrdnju o veličini traga. Zato je veličina izračunata i offline, trenutnim kodom, nad **647 sačuvanih izvršenja**: 559 iz kampanje profilisanja (sintetička i TPC-H shema), 34 iz panela TPC-H i 54 logistička. Zbir čine kompresovani sirovi događaji i trag (`gzip`, nivo 3) i oko 0,1 MB pratećih datoteka, bez sačuvanog rezultata upita.

- Raspon je 0,68–2,83 MB, medijan 0,85 MB, a 90% izvršenja ostaje do 1,51 MB. Najveći izmjereni trag ostaje `q13_repart` iz uparenog mjerenja (3,66 MB).
- Sastavljanje traga na kontroleru trajalo je 0,35–2,09 s (`assembling_trace` u `after-results.json`).
- Deset TPC-H snimaka izostavljeno je jer sam SQL nije uspješno završen, pa nema traga.
- Veličina spool direktorija (`24–456 kB`) očitana je prije i poslije serije, ne tokom snimanja. Ne koristiti je kao najveće zauzeće tokom izvršavanja.

Pojedinačne vrijednosti: [`siri-uzorak.csv`](siri-uzorak.csv).
