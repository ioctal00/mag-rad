# H4: small external output and substantial internal execution

Status: completed offline audit of retained evidence. No SQL was executed and
no collector, accounting, diff or FCM semantics were changed. This is a
retrospective supplement, not a newly collected or preregistered experiment.

## Question and finding

H4 states that compact WAN output is insufficient to characterize regional
imbalance or noncolocated joins because internal processing/data movement can
remain dominant in the execution regime. We separate three assertions:

1. Equal small external flow does not determine the internal physical execution.
2. A regional intermediate-result preparation phase can occupy most of its
   owning regional statement, even when the external result is small.
3. Neither observation attributes total latency to a specific CPU, disk or
   network resource, or proves a universal bottleneck model.

**The first two assertions are supported in the retained cases.** The third is
a limit, not a failed requirement to decompose every resource. No larger FCM
training set is needed to establish these paired counterexamples.

## Selection and checks

`protocol.json` records the criteria and illustrative selection. Start with
declared repartition/colocated pairs from the 126-comparison corpus and the
20 hot-placement pairs from the earlier factor audit. No membership or runtime
improvement threshold selects cases. Retain pairs with observed external flow
at most 64 KiB in all four captures and matching declared context, except the
intended placement change. Join SQL variants may differ, as declared.

Of 51 candidate pairs, 18 meet this cutoff: five join pairs and 13 placement
pairs, using 36 states and 72 already retained captures. The other 33 exceed
the cutoff; they are not failed traces. `selection-audit.csv` records every
candidate. All 72 source traces were decompressed and checked against their
canonical SHA-256 and size. The captured SQL and original rendered SQL were
each checked against their own hashes; the runner removes the final semicolon,
so those two byte hashes are deliberately not conflated.

For every capture the audit also checks complete capture/trace status, strong
result verification, result hash, ordering semantics, output type signature and
row count against saved `run.json`. All four captures in each pair have the
same result contract. This proves equality on the tested data, not universal
SQL equivalence. Declared dataset/configuration equality is not an independent
database-snapshot or cache-state audit.

Placement input rows were recomputed from disjoint source scan operators using
`Actual Rows * Actual Loops`, mapped to worker hosts and reconciled with the
saved rollups. Repeated evidence is rejected, not added twice. This is scan
emission accounting, not a count of all physical page reads or unique tuples.

## Findings

- All 18 pairs retain exactly equal observed region--GAC rows and stream bytes.
- All five join pairs replace a repartition path with a colocated path. Their
  original measured repartition transfers range from 31,483,128 to 100,171,256 B.
  The absent post-intervention transfer measurement stays unavailable, not zero.
- All five repartition cases expose a single timed subplan linked to one owning
  regional statement. Across their ten captures, its duration fraction has
  median 97.8371%, MAD 0.2998 percentage points, range [96.1842%, 98.2527%], N=10.
  These are two captures of each of five cases, not ten independent workloads.
- Worker-row ISF changes in 12 of the 13 placement pairs; one does not change
  that summary. The unchanged case remains in the report. Equal external flow
  alone cannot tell which of these outcomes occurred.
- Thirteen of the selected pairs also satisfy the stricter 16 KiB cutoff.
  The 256 KiB entry in this supplement refers only to the already selected
  pairs, not prevalence in a newly expanded subset. The previous full-corpus
  16/64/256 KiB prevalence table remains in `regime-hypotheses-v1`.

The previously reported small-output state counts (110 of 498 eligible states,
six measured large repartition transfers, 31 temp-positive, 16 ISF >=2) are
unchanged. This supplement adds paired and scoped timing evidence, not new states.

## Two examples

The complete median/MAD/range/N values are in `paired-results.csv`.

**Join:** `shard-010:pair-dfae178e594f57ba4e37d7bf`, chosen for the smallest
external flow among eligible join pairs, not for latency gain. Both paths emit
192 boundary rows and receive 13,135 stream bytes, with eight final result rows.
The repartition path reports 31,483,128 transfer bytes. Its regional subplan
takes 15,100.025 ms median (MAD 1,048.305; range 14,051.720--16,148.330; N=2),
within a regional statement of 15,408.634 ms median (MAD 1,026.866;
range 14,381.768--16,435.500; N=2). Compute fractions per capture, not by
dividing the two medians: 97.9789%, MAD 0.2738 pp, range 97.7051--98.2527%, N=2.
Client durations are 15,610.824 versus 151.110 ms medians. The rewrite changes
access paths and physical relations as well as repartition; the difference
cannot be assigned exclusively to network transfer or spilling.

**Placement:** `shard-012-batch-120-skew-pilo-70e9784f1fc3` versus
`shard-012-batch-120-skew-pilo-94698becb03f`. Both receive 2,319 bytes and emit
50 boundary rows, yielding the same two final rows. EU scan emissions remain
130,000 and US emissions 2,500. EU worker emissions change from [0, 130,000]
to [65,000, 65,000], while US remains [1,500, 1,000]. Global worker ISF changes
3.9245 -> 1.9623; EU-local ISF changes 2 -> 1. These row values are identical
in both repeats (MAD 0, degenerate range, N=2 per state).

This changes worker placement **inside an already regionally imbalanced case**,
not the EU/US volume imbalance itself. Client latency actually increases from
653.210 ms (MAD .253; range 652.957--653.463; N=2) to 703.008 ms (MAD .060;
range 702.948--703.068; N=2). A more balanced row distribution is not a promise
of lower elapsed time. This negative timing outcome is intentionally retained.

## Why the timing fraction is meaningful, and what it excludes

`Subplan Duration` is read from `Distributed Query.Subplans` in the saved
regional plan. Its owner is matched by the same evidence artifact, not region
name alone. Only a unique owning regional hook interval and a single subplan
are used for the headline fraction. Nested operator times and parallel worker
durations are never summed. Invalid or ambiguous fractions remain unavailable.

At the studied [Citus 14.3 source revision](https://github.com/citusdata/citus/tree/5c292aaf0eda3c5e1744d6f47390cf11bffb978d),
`ExecuteSubPlans` in `src/backend/distributed/executor/subplan_execution.c`
measures elapsed time around `ExecutePlanIntoDestReceiver`, including producing
and writing the intermediate result. `ExplainSubPlans` in
`src/backend/distributed/planner/multi_explain.c` reports `durationMillisecs`
as `Subplan Duration`. This supports the field's scope; it does not turn it
into pure transfer time. Both numerator and denominator belong to the regional
backend, so no inter-host timestamp subtraction is required.

The >50% descriptive-majority criterion was specified for this retrospective
supplement after representative artifacts had been inspected, not preregistered
before historical collection. Report the actual 96.2--98.3% observations rather
than presenting passage of that threshold as statistical significance.

Historical trace capability manifests can leave a version-specific delivery
barrier unknown. This audit does not promote that capability to supported:
it uses the explicitly reported subplan duration and owner, not an inferred
cross-host schedule, complete fragment lifecycle, CPU attribution or causal
critical path. Different byte ledgers are not added or treated as cost shares.

## Reproduction and navigation

From the Citracer repository:

```bash
python3 experiments/h4-existing-evidence-v1/test_audit.py -v
python3 experiments/h4-existing-evidence-v1/run_audit.py \
  --corpus /path/to/retained-corpus/campaigns/merged-analysis \
  --output /tmp/h4-reproduction
```

The output must not already exist. Source data is read-only. `provenance.json`
records commits, source-code hashes, input hashes and the analysis environment.
New analysis code is identified by hash even before a commit. `trace-index.csv`
contains paths relative to the bases named in provenance; it does not include
database results or require contacting live infrastructure.

| File | Purpose |
| --- | --- |
| `protocol.json` | Question, selection, scope and limits |
| `results/selection-audit.csv` | All 51 candidate pair decisions |
| `results/capture-measurements.csv` | All 72 source-level measurements |
| `results/paired-results.csv` | Every included pair, median/MAD/range/N |
| `results/examples.json` | SQL, plan-node excerpts, scoped timings and worker rows for eight illustrative captures |
| `results/trace-index.csv` | Verified source trace, rendered/captured SQL and run references |
| `results/summary.json` | Counts and scoped timing findings |
| `results/SHA256SUMS` | Integrity of generated compact outputs |

The infrastructure final-evidence map links this package and retains the source
corpus. H4 is supported **in the tested physical scopes**. H1--H3 and the FCM
results are unaffected; no additional SQL is required to demonstrate these H4
claims. Production prevalence and per-resource causal latency remain outside
the result.
