# H3 linked profiles: reproducible output

Read the [Bosnian result](../../docs/pokazatelji/05-pojednostavljenje/h3/README.md)
and [state matrix](../../docs/pokazatelji/05-pojednostavljenje/h3/MATRICA.md) first.
This package contains derived data, not copies of the source traces.

## Files

| File | Grain and meaning |
| --- | --- |
| `tables/states.csv` | 21 states, five observations per state, compact median display |
| `tables/comparisons.csv` | 18 comparisons against the same-family baseline |
| `tables/components.csv` | State and scoped component, known count, median, min, max |
| `tables/component-comparisons.csv` | Paired scoped components and observed range relationship |
| `data/profiles.jsonl.gz` | 105 linked profiles with numeric operands, tree fingerprints and source references |
| `data/summary.json` | Counts and source, method, analysis and TIR hashes |

Scopes retain region, unique coordinator command, worker and input phase.
`eu/C1` and `us/C1` are analysis aliases, not globally unique collector IDs.
They are valid here only after verifying one command and one FDW path per
region in every trace. Original IDs remain in each profile's `evidence`.
No task, coordinator-stage or exchange row is an extra experimental unit.

## Numeric components

| Suffix | Meaning |
| --- | --- |
| `base_rows` | Rows emitted by attributed worker base-relation scans, not intermediate reads |
| `base_share` | Scope base rows divided by the parent population total |
| `output_rows`, `fdw_rows`, `rows` | Effective rows at the explicitly named boundary |
| `base_per_output` | Coordinator-command subordinate base rows per coordinator root output row |
| `fanin_per_output` | Total GAC Foreign Scan output per GAC final output row |
| `bytes_per_base` | FDW socket bytes per subordinate base row for the same command |
| `worker_isf`, `isf` | Existing normalized maximum imbalance on the indicated population |
| `task_ut`, `ut` | Existing effective-population fraction, sum(x)^2 / (N sum(x^2)) |
| `temp_blocks` | Root-plan written temp blocks, never inclusive operator sums |
| `temp_per_input` | Blocks per FDW input row at GAC, direct child input at local stage, or base/intermediate input at worker phase |
| `temp_per_output` | Coordinator root blocks per its measured output stream row, not an invented coordinator input counter |
| `target_file_bytes` | Sum of observed fetch-batch materialized bytes for one region and join input |
| `remote_share` | Fetch-batch bytes where source differs from target divided by all observed fetch-batch bytes in that input |
| exchange edge `share` | Source-target cell bytes divided by that same input's observed matrix total |

All ratios retain absolute operands in the same profile. Unknown is JSON
null and an empty numeric CSV field, never zero. Repartition absence is
structural non-applicability, not a fake all-zero exchange matrix.
Workload time is not a task-duration sum. `client_ms_median_context` is the
archived client median from the independent collection report, used only
for context and excluded from profile comparisons.

`target_intermediate_file_stat` and `function_result_scalar` are the two
accepted byte sources from Citracer's `core/data_volume.py`. The latter is
the byte count returned by `fetch_intermediate_results`, not its row count.
Both refer to materialized fetch bytes, not TCP traffic. Individual source
fragments have no producer byte measurement in these traces. No producer
normalization, copy factor or unobserved zero cell is inferred.

## Outcomes

`equal` means singleton equal observed ranges. `shift` means disjoint
observed ranges, without a significance or practical-importance claim.
`overlap_not_equivalence` is observed variation, not proof of equivalence.
`missing` preserves incomplete operands. Structure and temp-location maps
are compared separately, preserving node association.

`preserved_selected_profile` requires equality of all selected components
and both structural maps. `changed_component` requires an observed change,
not a different regime classification. `undecidable_full_profile` means
no resolved change but not full equality either. The counts of equal or
changed components are diagnostics, not votes, weights or independent
tests. The components include several node-local instances of the same
physical measure. There is no clustering vector or inferred pressure score.

Original hashes are checked during extraction. Supporting tests compare
the absolute totals against the earlier independent extractor. The
historical similarity rule and old FCM projections are not rewritten.

```bash
python3 -B scripts/analyze_h3_linked_profiles.py
python3 -B -m unittest discover -s scripts -p 'test_h3_linked_profiles.py' -v
```

Run these from the thesis root with the adjacent Citracer and infra repos.
`--source`, `--citracer` and `--output` can override their locations.
`--limit` is only a schema inspection mode and must use a different output
directory from a completed analysis.
