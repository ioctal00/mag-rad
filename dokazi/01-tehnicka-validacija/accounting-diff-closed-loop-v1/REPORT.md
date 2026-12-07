# Accounting and Diff: closed-loop evidence

Dataset ID: `628708c881808710965aa38484c03a903e4368ee099601b5ab786ef9a9d806c6`

The selected cases answer one practical question: after a DBA or developer changes SQL, placement, or memory, can Citracer state what physically changed without converting a coincident runtime delta into a causal verdict?

| Case | Intervention | Physical evidence | Runtime context | Safe conclusion |
| --- | --- | --- | --- | --- |
| regional-pushdown | Rewrite the query so the join and partial aggregation execute regionally. | `region_to_gac_rows` 641,806 -> 22; `region_to_gac_payload_bytes` 24,924,131 -> 1,676; `worker_to_region_payload_bytes` 17,668,096 -> 41,404 | 3887.9 -> 1380.7 ms | Reduction moved below the region-to-GAC boundary and the observed flow contracted. |
| regional-work-mem | Increase regional work_mem from 64 kB to 256 MB. | `max_statement_temp_written_blocks` 8,434 -> 0; `spill_operator_count` 130 -> 0 | 2007.6 -> 1756.5 ms | The retained runs no longer show temporary-block I/O or operator-level spill evidence; in-memory materialization may remain. |
| repartition-to-colocated | Use a colocated distribution strategy for the same logical result. | `repartition_transfer_bytes` 300,513,768 -> not applicable; `worker_to_region_payload_bytes` 95,420,416 -> 96,023,552; `spill_operator_count` 113 -> 14 | 115508.4 -> 19917.4 ms | The repartition mechanism and its measured transfer boundary disappeared; comparison remains valid at mechanism and rollup scope. |
| timing-only-repeat-control | none | `region_to_gac_rows` stable at 14,942; `region_to_gac_payload_bytes` stable at 1,184,961; `worker_to_region_payload_bytes` stable at 835,884; `max_statement_temp_written_blocks` stable at 0; `spill_operator_count` stable at 0; `worker_input_rows_isf` stable at 1.048 | 552.9 vs 452.1 ms | The selected physical account is invariant while elapsed time varies; the difference remains timing context. |

## Interpretation boundary

The pack deliberately preserves two outputs. Accounting reports typed, repeat-supported physical facts. Diff reports how those facts changed between declared, result-compatible states. Runtime is shown beside them, but no row assigns a percentage of runtime change to one physical change.

`trace-index.csv` links every claim to two concrete captures per state, including the canonical trace checksum and retained artifact reference. `provenance.json` pins the compact source files and all 14 source-shard analysis checksums.
