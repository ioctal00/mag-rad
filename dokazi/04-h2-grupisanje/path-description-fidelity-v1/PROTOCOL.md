# Numeric fidelity of regional descriptions

## Status and question

This is a bounded POST HOC analysis of previously inspected data and saved
models. Its protocol is hashed before computing the new outcomes. It is not
a new blind confirmation or a replacement for the original H2 protocol.

Question: how much of a held-out path's six numerical coordinates survives
replacement by one profile or by membership-weighted profiles? This tests
descriptive compression, not the causes of latency, human interpretability,
independent resource intensities, or unseen physical information.

No SQL, collector changes, feature search, model refitting, changes to K/m,
or selection of a preferred decoder after inspecting scores is allowed.

## Frozen inputs and population

Use path-features-freeze-v2 and path-clustering-v2, checking their manifests.
Keep all 936 state-paths / 444 states, the six coordinates and their order,
all 13 saved question-held-out folds, and each fold's saved centers/scaler.
All paths and repetitions of a state remain on one side of a fold. Check
the scaler against training rows only. Fold K may differ; do not replace it
with the full-model K=5. The full-data model is not used to predict test rows.

The six coordinates describe W/Rg, C/(K*S), local FDW rejection, worker ISF,
worker temp/W and regional temp/Rg. Fetch capacity is result-size context,
not measured WAN pressure. Temp/row is write volume per emission, not RAM
deficit. ISF cannot cover singleton worker groups. These limitations are not
fixed by renaming a cluster or by interpreting a zero as missing data.

## Fixed approaches

Let z be log1p(x), standardized by the saved training scaler. Memberships
are computed from the saved FCM centers with m=2, including the historical
1e-12 squared-distance floor. Hard labels are argmax of these same memberships.

Primary approach: actual fitted centers in z space.

1. fcm_center_hard: the dominant FCM center.
2. fcm_center_soft: sum_k u_k c_k, using the same FCM centers.
3. kmeans_center: the closest saved K-means center.
4. training_median: coordinatewise training median, weighted 1/paths(state).

Secondary approach: robust empirical profile descriptions, not new models.

5. fcm_profile_hard: coordinatewise weighted training medians among dominant
   members of the chosen FCM profile.
6. fcm_profile_soft: sum_k u_k p_k of exactly the same median profiles.
7. kmeans_profile: weighted training medians in the chosen K-means profile.

Within each profile the existing global training weight 1/paths(state) is
used, then renormalized within that profile. A weighted median is the
smallest sorted value whose cumulative weight reaches half the total. An
empty profile falls back to the training median and is reported. Profiles
are constructed without held-out rows or physical annotations.
This state-weighted baseline is not the optimal constant under a
question-balanced loss. Center/profile comparisons change both the summary
statistic and weighting, not only a geometrical center definition.

All mixtures are taken in z space, then inverted with expm1. Mixing raw
ratios is a different decoder and is not tried. Tiny roundoff below zero
may be clipped only on inversion; genuine negative or impossible bounded
values raise an error. The two approaches are reported side by side, not
used to select an ex post winner. No fitted supervised decoder is added.
Require finite values, nonnegative coordinates and ISF/rejection in [0,1]
up to 1e-9 roundoff; fetch capacity has no imposed universal upper bound.
Coordinatewise validity does not imply a physically realizable execution.

## Scores and interpretation

Primary error: absolute error in z space, averaged across six coordinates,
then paths within state, states within question, and finally questions.
Report every coordinate and question, not only the grand mean. Also report
the same calculation for paths with all four operator annotations known
and at least two equal to 1, renormalizing within this subset. This is a
descriptive subset, not new truth labels;
its population/coverage is reported, and absent questions are not zeros.

Secondary sensitivity: score five coordinates excluding C/(K*S), WITHOUT
refitting or changing any six-coordinate reconstruction, membership or
profile. This isolates its contribution to the score, not its effect on
training or encoding a test path. Report original-unit absolute errors
separately by coordinate; never average bytes/row with dimensionless ratios.

A difference hard minus soft is positive when membership improves fidelity.
Report state/question-weighted differences, numbers of question-wise wins,
and 2000 paired question-bootstrap percentile ranges (seed 20260923). These
resample question-level paired differences with replacement (13 questions
overall, six for coexistence), using linear 2.5th/97.5th quantiles. They
are descriptive sensitivity ranges, not independent significance tests:
training folds overlap, questions are related, and feature development used
this corpus. No p-values or post hoc significance threshold.

For each approach independently, call the overall descriptive advantage
demonstrated only if full membership has strictly lower six-coordinate MAE
than its matched hard description, the corresponding K-means description
and the training-median baseline, both overall and in the coexistence
subset. Otherwise report that this criterion is not met, including which
comparison fails. No binary regrading of the original H2 follows from this.
Neither the secondary profile approach nor the five-coordinate score can
rescue failure of the primary center criterion.

A richer vector can encode its argmax. These particular decoders may still
perform worse than hard assignment; that is not an information-theoretic
defect of membership. Better numerical reconstruction is also not proof
of a better physical diagnosis. Memberships consume the coordinates being
reconstructed: this is not unseen-coordinate prediction or equal-storage
compression. Matched FCM comparisons isolate decoding; K-means comparisons
also change the codebook. Neither fitting objective optimizes this MAE.
Record raw-zero-to-positive smoothing in
the two temp coordinates, ISF and local FDW rejection (1e-9 numerical tolerance)
as a descriptive caveat, not a new decision threshold or binary H2 test.
Report zero denominators, counts and magnitudes for every method. Never
repair reconstructed zeros using held-out annotations.

## Physical examples and coverage

Pick cases mechanically after calculating all outcomes, using the primary
six-coordinate error. Ties use row_index. No hand-picked favorable plans.

- typical: closest to the median hard FCM path error over all paths;
- soft_help: median positive hard-minus-soft improvement;
- hard_help: median magnitude of negative hard-minus-soft improvement;
- mixed_limit: among known coexistence paths with soft error at least their
  median, choose the median soft error of that upper half;
- excluded: lexicographically first (state_id, match_key, capture_id)
  singleton-ISF exclusion, verified against upstream distribution provenance
  (outside the model, no fabricated predictions). If singleton evidence is
  absent, report this example unavailable instead of inferring it from a
  missing coordinate. Restrict model conclusions to the eligible subset.

If a category is empty say so. For selected included paths provide the
six actual values, all decoded values, fold memberships, annotations,
source capture/provenance IDs and actual operator/statement references.
Keep evidence identifiers in the package, not the main thesis narrative.

## Deliverables and stop rule

Code/tests live here. New immutable outputs go to final-evidence/
path-description-fidelity-v1, with protocol lock, source/code checksums,
scores, decoded rows, examples and a concise report. Update existing thesis
navigation, a compact claims table and the relevant manuscript discussion;
do not erase the earlier positive or negative results.

Stop after both fixed approaches and listed sensitivities. A weak or negative
finding completes this analysis just as a positive one does. No new features,
memory thresholds, cluster counts or SQL campaigns to improve the outcome.
