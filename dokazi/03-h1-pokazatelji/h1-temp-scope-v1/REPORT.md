# H1: separating temp scope from normalization

## Result

The review concern is supported by the offline control. With the temp metric
restricted to the GAC root, the absolute representation also answers all
16 held-out GAC-spill cases correctly. Normalization's original advantage
does not persist as an accuracy advantage in this scope-preserving view.

| Coordinates | Temp scope | Absolute correct/N | Normalized correct/N |
| --- | --- | ---: | ---: |
| Four, original | Maximum across statement roots | 8/16 | 16/16 |
| Four, replace only T | GAC root | 16/16 | 16/16 |
| Temp only | Maximum across statement roots | 8/16 | 16/16 |
| Temp only | GAC root | 16/16 | 16/16 |

Every 16/16 is 8/8 at 250k and 8/8 at 4M events; each 8/16 is 4/8 at
both volumes. All primary state decisions recur in each of three separate
repeat analyses, with no unresolved ties. These are the same states used in
several representations, not independent new observations.

## What was held fixed

Four SQL questions, medium-volume references from the other three questions,
whole-question holdout, original physical spill labels, log1p, train-only
population scaling, coordinate-median profiles, distance/tie rules, and
per-capture ratios followed by three-repeat state medians. The primary
scope control replaces only the temp numerator in the original four-dimensional
view. The temp-only checks diagnose the contribution of the other coordinates.

All 72 measured GAC-arm traces and original collector bundles were copied from
the frozen panel and verified against its file hashes. These form 24 states,
including reference states; they are not 72 independent SQL questions. Original
physical extraction and operator witnesses match the retained artifacts. All
128 original B decisions (state medians plus three repeats), their distances
and margins, and all 32 original reference models reproduced exactly.
No new SQL executions, model search, FCM refit or core collector changes.

## Physical explanation

Of these 72 captures, 36 have no operator-level GAC spill evidence. All 36
have explicitly zero GAC root temp writes, but a nonzero maximum across
statements because other locations write temporary data. The remaining 36
have both GAC spill evidence and positive GAC root temp writes. The global
maximum therefore discards information that directly matters to the target.

GAC temp is read once from the root, not summed with its inclusive descendants.
It is cumulative temp-written blocks times block size, not disk occupancy.
Every root counter matches the original collector-bundle GAC plan. Missing
or ambiguous roots/counters cause rejection, not imputation of zero.

The target still uses sort/hash spill properties, not a threshold on temp
bytes. Nevertheless, labels and counters share plan instrumentation. This
is a targeted diagnostic baseline, not independent collector validation or
proof that positive temp writes universally imply a GAC spill.

## Distance margins

All margins below are (wrong distance - correct distance)/(sum of distances).
They are dimensionless descriptive quantities, not probabilities or confidence
intervals. N=8 held-out decisions in each cell; the complete eight-combination
results are in results/summary.csv and results/summary.json.

| Four-coordinate temp scope / representation | Volume | Median | MAD | Range | N |
| --- | ---: | ---: | ---: | --- | ---: |
| Global maximum / absolute | 250k | 0.000421 | 0.001970 | [-0.002034, 0.004372] | 8 |
| Global maximum / absolute | 4M | 0.000691 | 0.001634 | [-0.000963, 0.004470] | 8 |
| Global maximum / normalized | 250k | 0.004197 | 0.001421 | [0.000336, 0.008657] | 8 |
| Global maximum / normalized | 4M | 0.004970 | 0.002061 | [0.000892, 0.019249] | 8 |
| GAC root / absolute | 250k | 0.001476 | 0.000202 | [0.000312, 0.001803] | 8 |
| GAC root / absolute | 4M | 0.001741 | 0.000218 | [0.000601, 0.001997] | 8 |
| GAC root / normalized | 250k | 0.005542 | 0.000987 | [0.000898, 0.007406] | 8 |
| GAC root / normalized | 4M | 0.005944 | 0.000904 | [0.003926, 0.015636] | 8 |

The original normalized medians are about 0.42% and 0.50% of summed distances.
The scope-preserving four-dimensional variants also have small margins.
Successful decisions over three repeats do not demonstrate broad robustness.
Large margins in the temp-only spaces are not a directly comparable effect
size: the distances are defined in different representations.

## H1 interpretation

Keep H1 partially supported for the original representation and task. The
original 8/16 versus 16/16 result is unchanged, but is not evidence that
normalization is necessary or generally superior for GAC spill recognition.
Preserving the location of the temp measurement removes the observed accuracy
gap in this panel; a single localized absolute metric is sufficient here.
The four related aggregate SQL questions remain a narrow workload family.
Neither more repeats nor this post-result control establishes human
interpretability or portability to arbitrary SQL, hardware or data.

This supports retaining physical scopes in accounting before compressing
them into a vector. It does not justify replacing the frozen vector or
silently relabeling original results. No new hypothesis confirmation is claimed.

## Provenance and process

The comparison matrix was written before computing this control, after the
review of the original panel. It is explicitly retrospective. An initial
CSV export failed because the summary duplicated the N key; the serialization
was corrected without changing any numeric procedure or result. That working
attempt is outside the final package and outside the analytical sample.

The new package is h1-temp-scope-v1; the parent h1-physical-transfer-v2 and all
older handoffs remain unchanged. This supplement must accompany them when
reviewing the updated H1 interpretation.
