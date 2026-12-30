# H3 after the collector memory repair

This is a fresh execution of the [frozen H3 design](../h3-controlled-panel-v1/protocol.json),
not a replacement of historical measurements. The old OOM panel remains
archived as [v1](../h3-controlled-panel-v1/README.md). The
[memory repair](../collector-memory-repair-v1/README.md) is a separately
authorized engineering change preceding this panel.

Completed: the four-state pilot completed all 16 captures, including
12 measured captures and four warmups. `pilot-gate.json` records independent
result-hash validation, raw trace hashes, stable writer PIDs, resource checks
and successful network/schema restoration. The main panel completed 129/129
attempts: 21 warmups, 105 measured captures (five per state), and three terminal
baseline sentinels. No failed attempt was replaced by a retry. All 145 pilot
and main traces have complete canonical and capture quality and independently
computed expected-result hashes. Completeness is not confirmation of H3.

## What is held fixed

SQL text within each family, event-value generation, reference catalogue,
topology, collector build, session settings, model parameters and physical
similarity criteria follow the original protocol. Volume, added GAC egress
delay and regional event share vary one at a time. Only isolated H3 schemas
are created, and network shaping has an automatic restoration watchdog.

The main design has 21 states in three families: regional aggregation, GAC
fan-in/finalization and a regional repartition join. Each state has one warmup
and five measurements; three terminal baseline sentinels give 129 completed
executions. Neither repeated executions nor regional worker tasks become
independent FCM training samples. The original four-coordinate FCM is frozen;
new captures are projected without refitting or re-standardizing the model.

## What changed in the execution harness

Before preparation and before/after each capture, the harness records available
memory, disk reserve, writer/agent/controller process memory and queue status.
Low memory, writer swap, stale status or insufficient disk stop collection.
The main runner also enforces unchanged writer PIDs online; the pilot's saved
PID sequence was checked offline before permission to proceed. These probes
are outside the client SQL timing interval. They are additional observations,
not evidence that the surrounding environment is entirely unperturbed.

An explicit repair-validation file and deployed binary/module fingerprints
are required while historical `STOP.json` remains present. All completed
captures are saved and hash-checked before controller deletion. Rejected or
failed attempts are retained; no automatic retry replaces an analytical slot.

## Pilot interpretation

`pilot-results/` contains measured-state median, MAD, range and N, plus raw
capture-level values. Physical counts reproduce the earlier aggregation pilot:
200,000 regional input rows produce 16 boundary rows and 904 received stream
bytes; doubling volume gives the same 16 rows and 920 bytes. Reduction
locations and operator-type sets recur. The halved normalized output/input
ratio nevertheless fails the original strict numeric-similarity criterion.
This is an interpretable change in a ratio, not permission to relax the
criterion after observing it.

Equal dominant FCM membership for WAN/skew is not proof that WAN or imbalance
has no effect: those axes are not included in the four-coordinate model.
The network probes and observed regional shares remain separate evidence.
New timings are not pooled with the old memory-pressure pilot.

## Main findings

The recorded main capture interval was 03:00:33--03:48:55 UTC on 2026-09-08
(48 min 22 s, including control/probe time, not a query-latency statistic).
`main-results/state-results.csv` gives median, MAD, range and N for each state;
`capture-measurements.csv` retains warmups and sentinels with explicit flags.
The 18 contrasts compare two nonbaseline levels per factor and query family.

| Controlled factor | Contrasts | Same operator-type sets and reduction locations | Strict physical similarity | Same dominant frozen FCM prototype |
| --- | ---: | ---: | ---: | ---: |
| Event volume | 6 | 6 | 0 | 6 |
| Regional event distribution | 6 | 6 | 6 | 6 |
| Added network delay | 6 | 6 | 6 | 6 |

The strict criterion requires the original normalized-flow threshold as well
as recurring operator types, reduction locations and spill/repartition classes.
No threshold was changed after observing these results. Volume changes fail
that criterion even though operator-type sets recur: for regional aggregation
the output stays at 16 rows while input changes; for GAC fan-in the input to
finalization grows relative to the fixed eight-row final output. Equal operator
sets are not a claim that every plan node and task execution is identical.

The volume contrasts' membership TVD has median 0.0001823, MAD 0.0000944,
range [0.0000827, 0.0075476], N=6; regional redistribution gives median
0.0023370, MAD 0.0023361, range [0, 0.0266796], N=6. All six network contrasts
have zero TVD. Stable membership is unsurprising when the frozen model lacks
network and imbalance coordinates; it does not establish invariance of the
whole execution.

A concrete network control illustrates this limitation. GAC fan-in moves the
same 200,000 rows and 4,208,501 received stream bytes at all three delay levels,
but client latency changes:

| Added GAC egress delay | Median latency (ms) | MAD (ms) | Observed range (ms) | N |
| --- | ---: | ---: | --- | ---: |
| 0 ms | 1,055.3 | 17.3 | 922.6--1,139.6 | 5 |
| 20 ms | 7,040.6 | 26.7 | 6,990.5--7,083.3 | 5 |
| 60 ms | 19,346.0 | 46.7 | 19,299.3--19,546.5 | 5 |

This is configured one-way GAC egress delay, not a claim about a public WAN
or a doubled RTT. TCP connection probes and qdisc counters are retained for
each capture. Regional preparation/schema checks confirm the event shares.
For the join, the account's combined input share also includes the fixed
dimension scans, so 70% and 90% EU event shares appear as about 68.52% and
87.04% of total recorded input; that is not a failed placement intervention.

**H3 interpretation:** these controls support recurrence of the selected
physical mechanisms across all three factors in this restricted panel. They
do not establish a universally invariant normalized regime vector: strict
numeric similarity fails in the six volume contrasts. Frozen FCM membership
alone would conceal some external changes. This closes the previously missing
isolated volume/network controls without promoting H3 to a general theorem.

## Live collector and server validation

Every capture passed resource admission and result checks. Writer PIDs stayed
unchanged throughout the panel; no writer swap, queue drops, oversized drops
or write failures were recorded. The final all-host audit found writer RSS
10,520--18,616 KiB and agent RSS 29,664--64,000 KiB, with zero swap for both.
The controller retained approximately 30 MiB of old swapped pages; this is not
a zero-swap claim for every process on GAC. Host available memory was
1,182--1,328 MiB, and GAC still had 12.7 GiB free disk.

Network configuration was restored, isolated H3 schemas were dropped, and
existing datasets, foreign-server settings and global GUCs were unchanged.
The three final baseline sentinels are retained separately, not added as sixth
measurements to the state statistics. These observations validate this bounded
run, not indefinite uptime under arbitrary load.

## Sources

Live raw sources are under infrastructure
`generated/runs/citracer-hypotheses-v2/` in:

- `h3-preflight-memory-repaired-20260908/`;
- `h3-pilot-memory-repaired-20260908/`;
- `h3-main-memory-repaired-20260908/`.

Use the frozen v1 `analyze.py`, `frozen-model.json` and `test_analysis.py`.
The final package preserves exact executed runner copies and raw traces;
the three directories above must not be removed during cleanup.

The standalone handoff copy is infrastructure
`generated/final-evidence/h3-controlled-panel-v2/`. Its `TRACE_INDEX.csv`,
`ATTEMPTS.csv`, `PROCESS_RESOURCES.csv`, `PROCESS_RESOURCE_SUMMARY.csv`,
`REPRODUCE.md` and `SHA256SUMS` identify the actual data and offline checks.
The sibling `collector-memory-repair-v1/` package preserves the repair sources,
deployed fingerprints, resource snapshots and tests, including failed auxiliary
agent allocation thresholds and their controls.
