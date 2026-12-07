# H1: transfer of two separate physical properties

## Answer

Normalization helped preserve the GAC spill distinction across an unseen SQL
question and a 16x event-volume range. It did not improve reduction-location
accuracy, because both representations already answered that task correctly.
These are two separate physical answers, not three exclusive regime classes.
No FCM, user study, LLM evaluation or post-result tuning was performed.

| Task | Held-out event volume | Absolute correct/eligible | Normalized correct/eligible |
| --- | ---: | ---: | ---: |
| A: reduction location | 250,000 | 8/8 | 8/8 |
| A: reduction location | 4,000,000 | 8/8 | 8/8 |
| B: GAC disk spill | 250,000 | 4/8 | 8/8 |
| B: GAC disk spill | 4,000,000 | 4/8 | 8/8 |

All 16 planned decisions per task were eligible, with no unresolved ties.
For B, all four small spilled cases were incorrectly assigned the no-GAC-spill
profile by the absolute representation; all four large no-GAC-spill cases
were assigned the spilled profile. Normalization corrected all eight errors.
The predeclared criterion of more correct answers at both volumes is met for
B, not A. Across all three individual-repeat analyses, every individual
decision remains the same as the primary median-state decision.

## Why the difference is physically understandable

In `user_totals`, a large job without GAC spill has a larger absolute maximum
statement temp-write volume than a small job WITH GAC spill. The absolute
quantity therefore mixes the event volume with the materialization state.
Dividing by observed input separates those effects in this example.

The following values are median; MAD; [minimum, maximum], N=3 in every cell.
MB means decimal 10^6 bytes. `T=MP` is maximum cumulative temp-written volume
among statement roots, NOT peak disk occupancy and NOT specifically GAC I/O.

| Events | Observed GAC spill | T (MB) | T/(I+1) (bytes per input row) |
| ---: | --- | --- | --- |
| 250,000 | no | 4.374528; 0; [4.374528,4.374528] | 17.4980; 0; [17.4980,17.4980] |
| 1,000,000 | no | 17.489920; 0; [17.489920,17.489920] | 17.4899; 0; [17.4899,17.4899] |
| 4,000,000 | no | 69.959680; 0; [69.959680,69.959680] | 17.4899; 0; [17.4899,17.4899] |
| 250,000 | yes | 35.512320; 0.008192; [35.504128,35.528704] | 142.0487; 0.0328; [142.0159,142.1142] |
| 1,000,000 | yes | 136.126464; 0.040960; [135.643136,136.167424] | 136.1263; 0.0410; [135.6430,136.1673] |
| 4,000,000 | yes | 537.976832; 0.016384; [537.894912,537.993216] | 134.4942; 0.0041; [134.4737,134.4983] |

For a concrete source check, final-main capture 118 has zero GAC root temp
writes and 8540 temp blocks on each regional root; capture 068 has 4337 on the
GAC root and 534 on each regional root. These are individual source examples,
not substitutes for the three-repeat summaries. The GAC no-spill answer comes
from explicit operator fields; nonzero regional temp activity is not denied.
This explanation is a post-result inspection of recorded measures, not a
newly fitted threshold or an alternative classifier.

## Reference construction and margins

Each of four folds entirely excludes one SQL question. The other three
questions at 1M events contribute six task-specific reference states. Each
representation fits its own log1p population-standardization parameters there,
then forms two coordinate-median physical profiles. Small/large states of the
held-out question are compared to those profiles. No held-out values or labels
enter the reference construction. All repeated captures of a question stay
together. There are 24 distinct held-out states underlying 32 overlapping
task-specific decisions, not 32 independent SQL families.

Raw margin is `d_wrong-d_correct`. It is positive for a correct answer; raw
margins from differently scaled spaces are not directly comparable. The
bounded contrast margin divides by `d_wrong+d_correct`. It is descriptive,
not a probability, confidence interval, or effect-size guarantee.

| Task / volume | Representation | Contrast margin: median; MAD; [min,max]; N |
| --- | --- | --- |
| A / small | absolute | 0.427304; 0.325755; [0.035006,0.805691]; 8 |
| A / small | normalized | 0.745814; 0.014070; [0.184180,0.835404]; 8 |
| A / large | absolute | 0.656697; 0.094821; [0.054590,0.792900]; 8 |
| A / large | normalized | 0.773764; 0.036719; [0.399121,0.914907]; 8 |
| B / small | absolute | 0.000421; 0.001970; [-0.002034,0.004372]; 8 |
| B / small | normalized | 0.004197; 0.001421; [0.000336,0.008657]; 8 |
| B / large | absolute | 0.000691; 0.001634; [-0.000963,0.004470]; 8 |
| B / large | normalized | 0.004970; 0.002061; [0.000892,0.019249]; 8 |

B's positive margins remain small relative to total distance. Stable decisions
in three repeats do not establish robustness to arbitrary unseen perturbations.
A's larger descriptive margins do not create a primary accuracy advantage.

## Collection and audit

The final panel completed 144/144 attempts: 36 warmups and 108 measurements over
36 states. All result hashes matched an independent deterministic calculation.
All canonical and capture-quality statuses were complete; both physical labels
were stable within every three-repeat state. Source-plan audits match all 144
main and six pilot captures, including separately captured Citus internal stages.

The six-capture pilot and twelve warmups from a stopped preparation attempt
are outside the primary analysis. Total new captures are 162. The stopped
attempt exposed an external ground-truth reader omission of worker aggregates;
it was corrected to match the already-frozen protocol before measured rounds,
without changing core Citracer or numerical coordinates. Both old and corrected
records remain available. Two earlier setup failures occurred before any query
capture. See `IMPLEMENTATION.md` and the package's attempt inventory.

Actual target GAC work_mem is 64kB/65536kB; regional and worker work_mem stays 64kB.
Each capture has two regional statements,16 worker tasks per region, two
FDW branches with fetch_size1000 and async disabled, and GAC native parallelism
disabled. The same frozen deployment was used throughout. Seven active hosts
use PG 18.4, Citus 14.0-1 on regional nodes, citracer_pg 0.10.0 and Linux
5.15.0-185-generic; exact deployed binary/module fingerprints and dirty-source
provenance are retained rather than identifying the build by commit alone.

Main capture time was 12:37:52--13:28:34 UTC on 2026-09-08 (50 min 42 s), including
external probes/transport, not an overhead statistic. There was no added WAN
delay/loss intervention. TCP connection probes and qdisc evidence remain in
the package. Resource admission passed throughout. Cleanup reports restored
network and removed isolated schemas, with existing datasets, shared foreign
servers and global GUCs unchanged.

## Meaning for H1

**The transfer motivation behind H1 has task-specific support for GAC
materialization state in this panel.** For reduction location, no accuracy
advantage was demonstrated. Original H1 interpretability was not directly
measured and is not universally confirmed by 16/16. The test does not establish
hardware independence, new pressure classes, or fuzzy-membership usefulness.

The four related aggregate questions, fixed top 50 output, deterministic
generator, fixed regional settings and dimension sizes bound the conclusion.
The original four-coordinate vector is deliberately unchanged; not every ratio
is scale-invariant (`F/O` grows with input), and T still loses physical scope.
These results justify neither removing absolute amounts from Accounting nor
replacing explicit operator evidence with this nearest-profile exercise.

The earlier same-SQL6/6 control is retained separately. It is not overwritten
or pooled with this panel. The 1,000-execution corpus was not rerun.

## Files

Standalone evidence package: infrastructure `generated/final-evidence/h1-physical-transfer-v2/`.
Read `REPRODUCE.md` first. It contains exact source copies, `main-analysis/`,
`TRACE_INDEX.csv`, `SUPPLEMENTARY_TRACE_INDEX.csv`, source-plan audits,
`CONTEXT_INDEX.csv`, `RESOURCES.csv`, `NETWORK.csv`, `ATTEMPTS.csv` and hashes.
The public experiment directory keeps the protocol, code, tests and compact
summary; raw sources remain in the evidence package, outside Git.
