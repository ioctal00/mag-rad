# Grupisanje regionalnih putanja

**936 putanja iz 444 stanja; šest zaključanih koordinata.** Bez novih SQL izvršenja.

## Geometrijsko poređenje

| K | FCM silhouette | K-means silhouette | Prihvatljiv za kartice |
|---:|---:|---:|---|
| 2 | 0.5343 | 0.5523 | da |
| 3 | 0.5273 | 0.5574 | da |
| 4 | 0.5829 | 0.6062 | da |
| 5 | 0.6490 | 0.6490 | da |
| 6 | 0.6824 | 0.6831 | ne |

Odabrani K: **5**. Izbor koristi unaprijed zapisano zajedničko pravilo, ne fizičke oznake.
Silhouette ocjenjuje dominantne oznake, ne dodatnu vrijednost članstva.

## Očuvanje planskih dokaza

Izostavljeno je cijelo SQL pitanje. Svaki fold ponovo fituje skalu, modele, K i opis profila samo na preostalim pitanjima.
Skor je srednja kvadratna greška prema opaženoj pojavi; **niže je bolje**. Najprije se prosječi po stanju, zatim po pitanju.

| Dokaz | Puni FCM | Dominantni FCM | K-means | Bez grupisanja |
|---|---:|---:|---:|---:|
| worker_operator_spill_present | 0.07318 | 0.07111 | 0.07319 | 0.16965 |
| regional_operator_spill_present | 0.09720 | 0.11554 | 0.11541 | 0.09173 |
| observed_worker_join | 0.20716 | 0.21203 | 0.21214 | 0.24140 |
| observed_regional_aggregate | 0.05370 | 0.05859 | 0.05859 | 0.05417 |
| macro | 0.10781 | 0.11432 | 0.11483 | 0.13924 |
| Najmanje dvije opažene pojave | 0.22919 | 0.26066 | 0.26256 | 0.37515 |

Prednost punog članstva prema protokolu: **demonstrirana za ovaj zadatak**.
To je ograničena provjera sažimanja četiri planska dokaza, ne opovrgavanje FCM-a, dokaz uzroka ili potpuna provjera H2.
Planski dokazi su odvojeni od numeričkog ulaza, ali potiču iz istih tragova; spill je povezan s temp koordinatama.
Uspješnih foldova: 13/13. Izostanci su navedeni u folds.json.

## Dva snimka istog stanja

Dominantna FCM oznaka ista je u 936/936 parova; K-means u 936/936.
p90 promjene članstva (TVD): 0.
Ovo je projekcija replika na opisni model fitovan njihovim medijanima, ne nezavisan test generalizacije.

## Čitanje rezultata

- [Kartice profila](PROFILE_CARDS.md): centri u izvornim jedinicama, rasponi stvarnih članova i dokazne oznake.
- `profiles.json`, `assignments.csv`, `representative_cases.csv` i `representative_plans.jsonl.gz`: precizni slučajevi i planovi.
- `absolute_capture_values.csv`: apsolutni brojači i nazivnici za svaku uključenu repliku, bez grupnog sabiranja.
- `sweep.csv`, `folds.json`, `h2_scores.csv`, `h2_predictions.csv`: svi K, podjele i ishodi, uključujući nepovoljne.
- `model.json` i `manifest.json`: zamrznuti modeli, transformacija, verzije i porijeklo.
Klaster je kombinacija odabranih fizičkih opisa, ne zaseban pritisak. Regionalna putanja nije cijelo izvršenje.
WAN kašnjenje, zasićenost veze, GAC rad i rijetke razmjene nisu šest koordinata; njihove dokaze treba čitati zasebno.
H1/H3 kontrolni paneli nisu korišteni za fit niti su ovim korakom proglašeni novim slijepim testom.
