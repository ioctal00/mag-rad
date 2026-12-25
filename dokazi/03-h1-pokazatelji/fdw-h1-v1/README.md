# FDW: numericki obracun

Retrospektivni B/C, ne nova ocjena cijele H1.

Vrijednosti su po FDW grani. Raspon se prikazuje ako se grane ili ponavljanja razlikuju.

| Kontrast | B prije | B poslije | B/C prije | B/C poslije | Promjena B (%) | Promjena B/C (%) | Ishod |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| fdw-line-volume-1 | 3211003 | 12843463 | 160.55015 | 160.5432875 | 299.9829025385526 | -0.00427436536185111 | podrzano |
| fdw-line-width-1 | 5142343 | 12843463 | 64.2792875 | 160.5432875 | 149.75897173720227 | 149.75897173720227 | podrzano |
| fdw-line-width-2 | 12843463 | 43646183 | 160.5432875 | 545.5772875 | 239.83188957682208 | 239.83188957682208 | podrzano |
| fdw-line-discard-1 | 12843463 | 12843463 | 160.5432875 | 160.5432875 | 0.0 | 0.0 | podrzano |
| fdw-line-discard-2 | 12843463 | 12843463 | 160.5432875 | 160.5432875 | 0.0 | 0.0 | podrzano |
| fdw-line-discard_volume-1 | 3211003 | 12843463 | 160.55015 | 160.5432875 | 299.9829025385526 | -0.00427436536185111 | podrzano |
| fdw-line-fetch-1 | 12843463 | 12836887 | 160.5432875 | 160.4610875 | -0.051201144115103535 | -0.051201144115103535 | neodlucivo |
| fdw-line-fetch-2 | 12836887 | 12834551 | 160.4610875 | 160.4318875 | -0.018197558333262573 | -0.018197558333262573 | neodlucivo |

Fetch: neodlucivo za prakticnu stabilnost jer tolerancija nije zadana.
Promjena je izmjerena. Stroga jednakost omjera nije ostvarena.
Ishodi se odnose na navedena ocekivanja, ne osam nezavisnih potvrda H1.
