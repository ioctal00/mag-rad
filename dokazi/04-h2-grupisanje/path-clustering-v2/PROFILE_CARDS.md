# Fizički profili

Broj putanja nije broj nezavisnih eksperimenata. Centar je inverzna transformacija prototipa, ne prosjek izvornih redova. Raspon p10–p90 i medijan pripadaju stvarnim dominantnim članovima.

## fcm / profil 1

587 putanja; 264 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 1.10931 | 1 | 1 | 1.2 |
| `fdw_visit_capacity` | 0.97135 | 0.917909 | 0.995025 | 0.9995 |
| `fdw_local_rejection` | 0.00913814 | 0 | 0 | 0.032465 |
| `worker_input_isf_max` | 0.0300508 | 0.00831721 | 0.0259839 | 0.0908001 |
| `worker_temp_per_input_row` | 0.0104837 | 0 | 0 | 0 |
| `regional_temp_per_output_row` | 43.6844 | 30.0073 | 48.681 | 54.2078 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 1/587 poznatih.
- regional_operator_spill_present: 9/587 poznatih.
- observed_worker_join: 41/587 poznatih.
- observed_regional_aggregate: 0/587 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): dba_local_memory_topk: 271, event_filter_summary: 68, user_value_topk: 67, global_user_topk: 40.
Reprezentativni redovi iz različitih stanja: 404, 558, 580; identiteti i izvorni planovi su u pratećim datotekama.

## fcm / profil 2

90 putanja; 62 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 1.63198 | 1 | 1 | 57.4309 |
| `fdw_visit_capacity` | 0.957307 | 0.76 | 0.990099 | 0.999001 |
| `fdw_local_rejection` | 0.635493 | 0.547288 | 0.7739 | 0.965132 |
| `worker_input_isf_max` | 0.0342337 | 0.00976326 | 0.028 | 0.086072 |
| `worker_temp_per_input_row` | 0.153195 | 0 | 0 | 123.365 |
| `regional_temp_per_output_row` | 47.7174 | 30.0073 | 46.0063 | 76.9202 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 16/90 poznatih.
- regional_operator_spill_present: 8/90 poznatih.
- observed_worker_join: 32/90 poznatih.
- observed_regional_aggregate: 0/90 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): global_user_topk: 36, top_tenants: 10, user_segment_topk: 8, joined_user_value_topk: 8.
Reprezentativni redovi iz različitih stanja: 664, 446, 468; identiteti i izvorni planovi su u pratećim datotekama.

## fcm / profil 3

96 putanja; 55 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 3.09651 | 1.2 | 2.75899 | 4.87445 |
| `fdw_visit_capacity` | 0.976876 | 0.990099 | 0.998004 | 1 |
| `fdw_local_rejection` | 0.0329673 | 0 | 0.032116 | 0.03249 |
| `worker_input_isf_max` | 0.033596 | 0.0139368 | 0.028 | 0.0483442 |
| `worker_temp_per_input_row` | 67.4435 | 32.0171 | 93.88 | 135.741 |
| `regional_temp_per_output_row` | 74.4788 | 45.654 | 61.6448 | 567.378 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 96/96 poznatih.
- regional_operator_spill_present: 17/96 poznatih.
- observed_worker_join: 65/96 poznatih.
- observed_regional_aggregate: 0/96 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): user_value_topk: 31, user_segment_topk: 18, joined_user_value_topk: 17, joined_event_sample: 17.
Reprezentativni redovi iz različitih stanja: 22, 12, 8; identiteti i izvorni planovi su u pratećim datotekama.

## fcm / profil 4

88 putanja; 42 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 468.596 | 33.3333 | 193.569 | 2578.82 |
| `fdw_visit_capacity` | 0.230939 | 0.013 | 0.2475 | 0.914545 |
| `fdw_local_rejection` | 0.00746469 | 0 | 0 | 0 |
| `worker_input_isf_max` | 0.0320421 | 0.000144606 | 0.0255398 | 0.0408643 |
| `worker_temp_per_input_row` | 0.19529 | 0 | 0 | 0 |
| `regional_temp_per_output_row` | 5145.08 | 1638.4 | 11209.4 | 70904 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 5/88 poznatih.
- regional_operator_spill_present: 52/88 poznatih.
- observed_worker_join: 0/88 poznatih.
- observed_regional_aggregate: 15/88 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): event_raw_wide_sample: 48, dba_local_memory_topk: 34, distinct_active_users: 6.
Reprezentativni redovi iz različitih stanja: 233, 768, 833; identiteti i izvorni planovi su u pratećim datotekama.

## fcm / profil 5

75 putanja; 47 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 491.638 | 126.748 | 451.464 | 37357.5 |
| `fdw_visit_capacity` | 0.0773252 | 0.005 | 0.011 | 0.1 |
| `fdw_local_rejection` | 0.00830571 | 0 | 0 | 0 |
| `worker_input_isf_max` | 0.0550032 | 0 | 0.0281915 | 0.2 |
| `worker_temp_per_input_row` | 0.442764 | 0 | 0 | 51.1334 |
| `regional_temp_per_output_row` | 0.29065 | 0 | 0 | 0 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 18/75 poznatih.
- regional_operator_spill_present: 0/75 poznatih.
- observed_worker_join: 15/75 poznatih.
- observed_regional_aggregate: 22/75 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): top_tenants: 27, dba_local_memory_topk: 23, user_segment_topk: 15, distinct_active_users: 8.
Reprezentativni redovi iz različitih stanja: 279, 108, 742; identiteti i izvorni planovi su u pratećim datotekama.

## kmeans / profil 1

587 putanja; 264 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 1.11383 | 1 | 1 | 1.2 |
| `fdw_visit_capacity` | 0.972026 | 0.917909 | 0.995025 | 0.9995 |
| `fdw_local_rejection` | 0.00843461 | 0 | 0 | 0.032465 |
| `worker_input_isf_max` | 0.0428107 | 0.00831721 | 0.0259839 | 0.0908001 |
| `worker_temp_per_input_row` | 0.00343828 | 0 | 0 | 0 |
| `regional_temp_per_output_row` | 39.8075 | 30.0073 | 48.681 | 54.2078 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 1/587 poznatih.
- regional_operator_spill_present: 9/587 poznatih.
- observed_worker_join: 41/587 poznatih.
- observed_regional_aggregate: 0/587 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): dba_local_memory_topk: 271, event_filter_summary: 68, user_value_topk: 67, global_user_topk: 40.
Reprezentativni redovi iz različitih stanja: 432, 456, 582; identiteti i izvorni planovi su u pratećim datotekama.

## kmeans / profil 2

96 putanja; 55 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 3.00714 | 1.2 | 2.75899 | 4.87445 |
| `fdw_visit_capacity` | 0.989163 | 0.990099 | 0.998004 | 1 |
| `fdw_local_rejection` | 0.0218291 | 0 | 0.032116 | 0.03249 |
| `worker_input_isf_max` | 0.0304196 | 0.0139368 | 0.028 | 0.0483442 |
| `worker_temp_per_input_row` | 76.5984 | 32.0171 | 93.88 | 135.741 |
| `regional_temp_per_output_row` | 87.5075 | 45.654 | 61.6448 | 567.378 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 96/96 poznatih.
- regional_operator_spill_present: 17/96 poznatih.
- observed_worker_join: 65/96 poznatih.
- observed_regional_aggregate: 0/96 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): user_value_topk: 31, user_segment_topk: 18, joined_user_value_topk: 17, joined_event_sample: 17.
Reprezentativni redovi iz različitih stanja: 22, 12, 390; identiteti i izvorni planovi su u pratećim datotekama.

## kmeans / profil 3

90 putanja; 62 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 4.02344 | 1 | 1 | 57.4309 |
| `fdw_visit_capacity` | 0.930858 | 0.76 | 0.990099 | 0.999001 |
| `fdw_local_rejection` | 0.722854 | 0.547288 | 0.7739 | 0.965132 |
| `worker_input_isf_max` | 0.0510482 | 0.00976326 | 0.028 | 0.086072 |
| `worker_temp_per_input_row` | 1.37146 | 0 | 0 | 123.365 |
| `regional_temp_per_output_row` | 40.6521 | 30.0073 | 46.0063 | 76.9202 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 16/90 poznatih.
- regional_operator_spill_present: 8/90 poznatih.
- observed_worker_join: 32/90 poznatih.
- observed_regional_aggregate: 0/90 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): global_user_topk: 36, top_tenants: 10, user_segment_topk: 8, joined_user_value_topk: 8.
Reprezentativni redovi iz različitih stanja: 435, 457, 402; identiteti i izvorni planovi su u pratećim datotekama.

## kmeans / profil 4

88 putanja; 42 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 288.353 | 33.3333 | 193.569 | 2578.82 |
| `fdw_visit_capacity` | 0.365144 | 0.013 | 0.2475 | 0.914545 |
| `fdw_local_rejection` | 7.63278e-17 | 0 | 0 | 0 |
| `worker_input_isf_max` | 0.0217837 | 0.000144606 | 0.0255398 | 0.0408643 |
| `worker_temp_per_input_row` | 0.251486 | 0 | 0 | 0 |
| `regional_temp_per_output_row` | 10334.6 | 1638.4 | 11209.4 | 70904 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 5/88 poznatih.
- regional_operator_spill_present: 52/88 poznatih.
- observed_worker_join: 0/88 poznatih.
- observed_regional_aggregate: 15/88 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): event_raw_wide_sample: 48, dba_local_memory_topk: 34, distinct_active_users: 6.
Reprezentativni redovi iz različitih stanja: 91, 250, 567; identiteti i izvorni planovi su u pratećim datotekama.

## kmeans / profil 5

75 putanja; 47 različitih stanja. Isti globalni slučaj može imati putanje u više profila.

| Koordinata | Centar | p10 | Medijan | p90 |
|---|---:|---:|---:|---:|
| `worker_base_scan_emissions_per_regional_root_emission` | 923.561 | 126.748 | 451.464 | 37357.5 |
| `fdw_visit_capacity` | 0.0427669 | 0.005 | 0.011 | 0.1 |
| `fdw_local_rejection` | 0.00052308 | 0 | 0 | 0 |
| `worker_input_isf_max` | 0.0813916 | 0 | 0.0281915 | 0.2 |
| `worker_temp_per_input_row` | 1.25727 | 0 | 0 | 51.1334 |
| `regional_temp_per_output_row` | 0 | 0 | 0 | 0 |

Opaženi dokazi među dominantnim članovima:
- worker_operator_spill_present: 18/75 poznatih.
- regional_operator_spill_present: 0/75 poznatih.
- observed_worker_join: 15/75 poznatih.
- observed_regional_aggregate: 22/75 poznatih.

Najzastupljenije porodice (opis, ne istina klastera): top_tenants: 27, dba_local_memory_topk: 23, user_segment_topk: 15, distinct_active_users: 8.
Reprezentativni redovi iz različitih stanja: 522, 279, 429; identiteti i izvorni planovi su u pratećim datotekama.

