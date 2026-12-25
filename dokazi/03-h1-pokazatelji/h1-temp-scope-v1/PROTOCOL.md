# H1 temp-scope control

This is a post-result diagnostic control prompted by the loss of location in
the original maximum-statement temp metric. It is not a new preregistered H1
panel and does not replace h1-physical-transfer-v2. No new SQL, no thresholds
fitted to outcomes, no new questions, no change to labels or core accounting.
The following design is fixed before computing the control results.

## Input and physical target

Use all 72 measured captures (24 states, three repeats) in arms gac_high and
gac_low of the final main attempt, including medium-volume reference states.
Exclude pilot, warmup and regional-preaggregation arms. Recheck compressed
and raw trace hashes, source-bundle hashes, original physical extraction and
original plan witnesses. Require exactly one GAC root, an explicit finite
nonnegative Temp Written Blocks counter and a positive block size. Compare
the root counter to the original collector-bundle GAC plan. Do not sum
inclusive parent/child counters or replace a missing counter with zero.

The target remains the original operator-level GAC spill answer, derived
from sort/hash properties, NOT from the new temp coordinate or work_mem.
The root counter and label still come from the same plan instrumentation:
this is a diagnostic baseline, not an independent measurement validation.

## Fixed comparisons

Two scopes: original maximum over statement roots (global_max), and the
target GAC root (gac_root). Two coordinate sets: the original four-coordinate
view with ONLY T replaced, and a temp-only diagnostic view. For each, compare
absolute with normalized values, for eight fixed combinations in total.

- Full absolute: (R, B, F, T_scope).
- Full normalized: (R/(I+1), B/(I+1), F/O, T_scope/(I+1)).
- Temp-only absolute: T_scope.
- Temp-only normalized: T_scope/(I+1).

Use the frozen original fit/score implementation: log1p, representation-specific
population standardization fitted on reference data only, coordinate-median
profiles, Euclidean distance and the original tie tolerance. In four folds,
hold out one entire question, train on the other three at 1M events, test at
250k and 4M. Summarize three captures by coordinate medians AFTER computing
per-capture ratios. Repeat the full procedure on each repeat separately.

Reproduce every original B decision, distance, margin, scaler and profile
before interpreting a control. Record all eligible/incorrect/unresolved cases.
No tuning after seeing results. Report counts out of 8 per volume and 16 total;
margins use median, MAD, min, max, N. No p-values or pooling repeats as new
questions. Margins in different spaces are not effect sizes or uncertainty.

## Interpretation

The 2x2 scope/normalization comparison in four dimensions tests whether the
original advantage survives retaining location. Temp-only results separately
examine whether other coordinates obscure an already informative local
counter. Neither success nor failure proves a universal property of normalized
metrics, human interpretability or robustness to new workloads. Keep H1's
partial status and the original panel unchanged. Archive code, input copies,
source references, hashes, decisions, folds, summaries and a readable report
in a new final-evidence package. A replay must work without source repositories
or databases and must reproduce results exactly.
