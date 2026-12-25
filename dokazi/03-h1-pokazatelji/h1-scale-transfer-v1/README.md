# H1: physical-description transfer across event volumes

## Answer

**Normalization did not improve correct physical-pattern assignments in this
panel.** Absolute and normalized descriptions both scored 6/6. This closes the
specified technical evaluation with no demonstrated advantage, not with a claim
of universal equivalence or a refutation of every possible interpretation of H1.
No human/LLM study, new SQL executions, FCM retraining or core changes were used.

The approved H1 wording remains unchanged. Its broad term "more interpretable"
is addressed here through one explicitly narrower consequence: preserving a
plan-grounded physical distinction when the number of events changes. It is not
silently redefined as classification accuracy, human readability or saturation.

## Simple method

1. Reuse the H3 v2 main panel at fixed regional split and zero added delay:
   three query families at 100k, 200k and 400k events, five captures per state.
   These are 45 retained executions, nine states, not 45 independent workloads.
2. Read the physical answer from operator plans: aggregation locations,
   repartition function-call evidence, and positive statement-root temp writes.
   All five captures agree for every state. Labels describe observed structure,
   not CPU/network bottlenecks or the experimenter's intended intervention.
3. Use each 200k state as an actual reference. Assign the 100k and 400k states
   to the nearest of those three reference descriptions. A match is correct
   only when its plan-grounded key agrees. This is a closed-set same-template
   transfer check, not generalization to unseen SQL questions.
4. Compare absolute `(R,B,F,T)` with `(R/(I+1),B/(I+1),F/O,T/(I+1))`.
   Both use log1p and coordinate-wise population standardization fitted once
   to the same 494 eligible historical corpus states, separately for each arm.
   None of the nine H3 states contributes to that fit. Distance is unweighted
   Euclidean; ties remain unresolved. Coordinate medians are calculated after
   per-capture normalization. MAD, range and N=5 accompany every state value.
5. The fixed primary criterion requires more correct normalized assignments
   at BOTH smaller and larger volumes. Repeat with the other two reference
   volumes and each of the five measurement rounds, without changing scaling.

`protocol.json` was written before this new comparison was computed, but after
H3 measurements had already been inspected. This is retrospective evaluation,
not a blinded, independently preregistered confirmation. No seed is necessary
for the deterministic analysis; the source panel records seed 20260908.

## Results

| Physical case | Test events | Absolute | Normalized |
| --- | ---: | --- | --- |
| Regional aggregation | 100,000 | correct | correct |
| Regional aggregation | 400,000 | correct | correct |
| GAC fan-in/final aggregation | 100,000 | correct | correct |
| GAC fan-in/final aggregation | 400,000 | correct | correct |
| Repartition with regional aggregation | 100,000 | correct | correct |
| Repartition with regional aggregation | 400,000 | correct | correct |

- Main comparison: 6/6 each, zero errors and zero unresolved ties.
- All three reference-volume choices: 18/18 each (includes the main six).
- Five individual rounds across those choices: 90/90 each. These are repeated
  sensitivity checks of the same cases, not 90 independent generalization tests.
- Reference self-match, reference-order reversal and family-label renaming pass.
- Both methods reach the ceiling on these three well-separated patterns. The
  panel cannot rank them on more difficult, unobserved or intermediate cases.
  Do not interpret equal success as statistical equivalence.

All distances and margins are in `results/comparisons.csv`; coordinate
median/MAD/range/N are in `results/states.json`. Margins in different standardized
representations are descriptive, not directly comparable accuracy improvements.

## Why relative is not automatically scale-independent

Regional aggregation emits 16 region-GAC rows at all three volumes (median 16,
MAD 0, range [16,16], N=5 each). Its absolute output is already invariant;
`R/(I+1)` decreases from about 0.00016 to 0.00004 as input grows fourfold.

For GAC fan-in, `R/(I+1)` remains approximately 1, but `F/O` goes from 12,500
to 25,000 to 50,000 (MAD 0 and min=max at each level, N=5). Final output remains
eight rows. Ratios answer specific physical questions; they do not all remove
scale. The dimension tables remain fixed while event volume changes, so this
is not uniform multiplication of every relation. It tests neither new hardware
nor unknown database configurations.

Repartition and non-repartition aggregation are distinguished in this panel
also by temp-write presence. This correlation does not mean that the four
coordinates identify repartition independently of spill in general. Previously
observed equal-vector/different-worker-distribution cases remain a scope limit;
omitted skew is not recoverable by collecting more identical-coordinate samples.

## Integrity and a discovered diagnostic limitation

All 45 compressed and decompressed trace hashes and byte sizes match the H3
index and attempt records. Results have strong, complete contracts and identical
hashes within each state; equality is NOT required across event volumes.
The four coordinates agree with Citracer's feature API. Root temp maxima are
cross-checked against canonical metrics, without summing inclusive counters.

During preparation an initially over-strong cross-check treated zero
`repartition_marker_count` as absence of repartition. Source inspection showed
that the metric counts a narrower marker set; recorded worker Function Scans
contain `read_intermediate_results('{repartition_...}')` even when that counter
is zero. The corresponding stage metric has unavailable lifecycle coverage.
The experiment therefore records both diagnostics but uses plan function fields
as its independent presence evidence, as required by the original protocol.
It does not claim complete fragment-lifecycle reconstruction. The H3 analyzer's
marker-only `repartition_present` field must not be read as mechanism absence;
its equality across volume pairs alone is insufficient evidence of presence.
No source trace, collector or accounting definition was altered. Both failed
preparation checks occurred before distance results were computed.

Historical scaling uses the previously audited compact corpus inputs. Their
988 underlying traces were NOT all rehashed again in this task; this is clearly
separate from the fresh verification of all 45 H3 traces. Training and test trace
hashes are disjoint. Source build versions, kernel, configs and timestamps are
preserved in the package's `source-context/`, not inferred from the current host.

## Reproduction and retained evidence

Final standalone package:
`master-regimes-infra/generated/final-evidence/h1-scale-transfer-v1/`.
It contains all 45 compressed traces, historical compact audit input,
source context, frozen protocol, extraction/analysis code, tests and results.
The package is approximately 45 MiB and remains outside Git. The small source
and result summaries in this experiment directory are suitable for Git.

From an extracted package, using Python 3.10+ standard library:

```sh
sha256sum -c SHA256SUMS
python3 evaluate.py run --package . --output /tmp/h1-reproduced
```

The run rehashes and re-extracts all 45 plans before comparing representations.
`pytest -q test_evaluation.py` is optional for contract tests. No DB connection,
repository layout or Citracer installation is needed to replay the package.
Building the package initially uses Citracer only to independently cross-check
the feature API. Keep the package and original H3 evidence; do not replace old
results or describe this analysis as 45 new executions.

## Thesis conclusion

H1 is **not supported in the tested operational sense of improved transfer of
physical distinctions across event volume**: both representations succeeded on
all cases. Normalized measures remain useful descriptions of ratios, not proven
superior universal regime indicators. Retain absolute magnitudes alongside them.
The broad approved hypothesis remains unconfirmed, but no longer solely because
there was no direct controlled test of this technical consequence.
