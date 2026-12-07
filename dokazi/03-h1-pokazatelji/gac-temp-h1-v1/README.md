# GAC temp: numerical readout

Separate scale and historical memory panels. State medians, repeat ranges in CSV.

| State | Input rows | Temp bytes | Temp bytes/input row |
| --- | ---: | ---: | ---: |
| category_tenant-gac_high-1000000 | 1000000 | 0 | 0.0 |
| category_tenant-gac_low-1000000 | 1000000 | 49225728 | 49.225728 |
| local-gac_fdw-hashagg-n20000-w128-m64-g2048 | 40000 | 3178496 | 79.4624 |
| local-gac_fdw-hashagg-n80000-w128-m64-g2048 | 160000 | 13213696 | 82.5856 |
| local-gac_fdw-sort-n20000-w128-m64 | 40000 | 50790400 | 1269.76 |
| local-gac_fdw-sort-n80000-w128-m64 | 160000 | 203030528 | 1268.9408 |

No invariant temp intensity presumed across scale or memory changes. No SQL executed.
