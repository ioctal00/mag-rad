# H1/H2: what existing evidence can and cannot test

Status: completed **offline feasibility and representation audit**, not a
confirmation/refutation of the approved hypotheses. No SQL, new model fit,
collector modification or human rating was performed. The unresolved collector
[OOM incident](../h3-controlled-panel-v1/INCIDENT.md) still blocks live tests.

## Findings

The audit uses 494 eligible states from 14 logical SQL questions. Their two
captures are repeat observations, not 988 independent query types. Source
values come from the previously hash-verified corpus audit; this pass also
decompressed and rechecked 28 selected raw traces, recomputed their four
coordinates and reconciled worker row counts with source scan operators.
It does **not** claim to have rehashed all 1,000 traces again.

### H1: information content is not readability

All 988 eligible capture records recover `(R,B,F,MP)` from the normalized
coordinates when their own `I` and `O` denominators are provided:

```text
R  = x1 * (I + 1)       B  = x2 * (I + 1)
F  = x3 * O             MP = x4 * (I + 1)
```

This check operates on individual captures, not products of separately
aggregated medians. `O` must be positive; unavailable denominators are not
filled with zero. The numerical round-trip tolerance is relative 1e-10 and
absolute 1e-8. Every tested record passes.

With these shared denominators the two displays contain the same recoverable
numeric facts, but may require different mental arithmetic. Normalization also
changes clustering geometry. None of this establishes which display an engineer
understands better. The previous silhouette comparison remains a separation
result, not an interpretability score. Without denominators a normalized-only
display loses absolute magnitude; it is not the same information-equivalent test.

The existing traces are sufficient to prepare a small direct comparison of
numeric displays. They do not supply the absent independent reviewer/participant
responses. A display task tests a **narrow operational consequence** of H1,
not the whole assertion that learned regimes become more interpretable.
Any regime-level task additionally needs reviewed prototype descriptions and
held-out SQL-family handling, as specified in the thesis follow-up plan.

### H2: distinguish missing features from hard-label compression

There are 407 distinct exact feature vectors among the 494 state records;
63 vector groups contain more than one state. No rounding or proximity
threshold is used to make vectors appear equal.

Sixteen pairs within exact-equality groups have disjoint observed ranges of
worker-row imbalance across their two repeats. Their FCM membership TVD is
zero. No conflicting mechanism sets were found inside these equality groups.
Pairs are descriptive and may share states; their count is not a significance
test. This is a concrete limit on recovering **worker distribution** from the
chosen vector, not a universal refutation of fuzzy descriptions.

For a deterministic projection through fixed centroids, identical inputs cannot
produce different descriptions, regardless of training-set size. Adding more
captures with these same coordinates cannot recover the omitted distribution.
It may improve other estimates but cannot remove this representational ambiguity.

One witness was independently reconciled with its four original plans:

| Quantity | First state | Second state |
| --- | --- | --- |
| EU worker scan emissions | 11,236; 188,764 | 101,935; 98,065 |
| US worker scan emissions | 96,750; 103,250 | 96,750; 103,250 |
| Global worker-row ISF | 1.88764 | 1.03250 |
| Four-coordinate vector | Identical | Identical |
| FCM memberships | Identical | Identical |

Every worker count and ISF shown is the same in both repeats: median equals
the displayed value, MAD=0, range=[value,value], N=2 per state. This counts
loop-aware scan emissions, not CPU work or unique disk reads. Source node
IDs and counts are retained in `results/source-evidence.json`.

The existing controlled comparisons provide a second distinction:

| Declared isolated control | Pairs | Same exact vector | Same dominant label | Other physical evidence |
| --- | ---: | ---: | ---: | --- |
| Hot-data placement | 20 | 18 | 20 | 18 disjoint worker-ISF repeat ranges |
| `work_mem` | 5 | 0 | 5 | All five have disjoint temp-write repeat ranges |

The five memory cases have nonzero membership movement recorded in
`controlled-pairs.csv`. They are candidates to inspect what full membership
retains beyond a hard label. A nonzero movement alone does not demonstrate a
correct mixed-regime description or improved task accuracy. The full coordinate
already carries the change, and K-means centroid distances remain a necessary
comparison when evaluating proximity information.

### Existing coverage and one real gap

At the descriptive received-stream cutoff of 1 MiB, requiring the condition in
both captures, the eligible states divide as follows:

| Received volume / temp-write evidence | States | Logical SQL questions |
| --- | ---: | ---: |
| Below cutoff, no temp writes | 84 | 9 |
| Below cutoff, positive temp writes | 90 | 10 |
| At least cutoff, no temp writes | 19 | 1 |
| At least cutoff, positive temp writes | 300 | 13 |
| Below cutoff, temp status changes between repeats | 1 | 1 |

The cells sum to 494; question counts overlap. This is measured co-occurrence,
not a label for competing resource pressures. Temp evidence may belong to GAC,
a region or a worker. A maximum across statements does not establish GAC-local
spill. The 64 KiB and 16 MiB alternatives are reported without retuning the
primary cutoff. At 16 MiB there are no no-temp high-volume cases.

There is therefore already substantial material for reviewing co-occurrence.
The weak corner is **large input without temp writes across multiple query
families**. More repeats of the existing 19 states would not add query diversity.
That is a specific possible reason for a small targeted panel, unlike adding
150 arbitrary executions to improve the chance of a positive H2 result.

## Prepared material

`results/draft-cases.json` contains 12 source-linked candidate cases from five
logical questions: three per primary volume/temp corner, selected round-robin
by question then state ID, without memberships or latency. Each has absolute
and normalized capture-level values and equal shared denominator context.
The three high-volume/no-temp cases necessarily belong to one question; this
imbalance is retained, not concealed. These are **draft inputs**, not a completed
blinded study, independently approved answer key or 12 independent workloads.

An independent engineer still needs to review answerability and source-backed
answers. Participant-facing cards must hide selection categories, source
scenario names and answer keys. H1 should balance question types so ratios
are not favored by asking only ratio questions. Do not show both versions of
one case to the same participant. H2 must compare full FCM membership, dominant
FCM label, K-means label and centroid distances with equivalent context.
The requested number of SQL executions cannot substitute for these evaluations.

## Decision and continuation

- **H1:** no new SQL is currently necessary for a small display-evaluation
  pilot. Human readability remains unmeasured. No hypothesis upgrade.
- **H2:** the chosen representation demonstrably cannot distinguish the
  identified worker-distribution cases. For its narrower flow/materialization
  domain, co-occurrence and memory-change examples already exist, but membership
  usefulness remains unmeasured. No general positive or negative verdict.
- **Conditional new panel:** only if a reviewed task requires missing clean
  endpoints/intermediate cases, use up to three SQL families, three fan-in
  levels and three memory settings. See the thesis follow-up decision document
  for the 150-attempt ceiling. A new vector is a separate prospectively justified
  model; do not silently broaden the current four-coordinate result.
- Repair and validate the collector memory lifetime and resource baseline
  before any live continuation. This pass did not resume the stopped H3 panel.

## Reproduction and evidence map

```bash
python3 experiments/h1-h2-feasibility-v1/test_audit.py -v
python3 experiments/h1-h2-feasibility-v1/run_audit.py \
  --corpus /path/to/retained/campaigns/merged-analysis \
  --output /tmp/h1-h2-audit-new
```

The source protocol preceded this pass's computed findings. Selection remains
retrospective because the corpus and earlier results were already available.
The primary documents for the meanings of these metrics are Citracer's existing
accounting contracts and `regime-hypotheses-v1`, not the short column labels here.

| Output | Purpose |
| --- | --- |
| `summary.json` | Counts and explicit non-verdict status |
| `roundtrip.csv` | All 988 per-capture normalization checks |
| `exact-vector-conflicts.csv` | All 16 equal-input/different-distribution pairs |
| `controlled-pairs.csv` | All 25 prior isolated controls without membership selection |
| `coverage.csv` | Physical co-occurrence coverage and threshold sensitivity |
| `draft-cases.json` | Candidate inputs, no invented reviewer assessments |
| `source-evidence.json` | Selected plan-node temp evidence and reconciled worker emissions |
| `trace-index.csv` | 28 newly verified compressed/uncompressed source hashes |
| `provenance.json` | Input/protocol/script hashes and audit scope |

The handoff supplement is
`master-regimes-infra/generated/final-evidence/h1-h2-feasibility-v1/`.
It preserves source inputs, selected raw traces, scripts and SHA-256 checks.
It is not automatically part of the older reviewer-handoff snapshot.
