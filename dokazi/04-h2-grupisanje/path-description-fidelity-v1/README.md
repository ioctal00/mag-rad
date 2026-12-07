# Numerical fidelity of regional descriptions

This is a post hoc readout of saved question-held-out models, not a new
SQL corpus, model fit, blind test or replacement for the original H2.

Read the integrated thesis model overview for the narrative. The primary
center comparison and the secondary median-profile comparison both fail
their stated descriptive-advantage criterion. All results are retained.

## Contents

| File | Purpose |
|---|---|
| PROTOCOL.md, RUN_LOCK.json | Fixed methods, case-selection rules and source/code checksums |
| summary.json, scores.csv | Overall and coexistence results; five-coordinate loss-only sensitivity |
| coordinates.csv, questions.csv | Every coordinate in standardized and original units; every SQL question |
| zero_smoothing.csv | Actual zeros reconstructed as positive, including their magnitudes |
| decoded.jsonl.gz, fold_audit.json | Held-out values, all readouts, memberships and training-profile provenance |
| examples.json, example_plans.jsonl.gz | Mechanical case selection, both captures, operator evidence and singleton exclusion |
| manifest.json | Sealed computational outputs |
| report-manifest.json | This reader-facing view and its generating script |
| audit/initial-before-median-fix.tar.gz | Superseded code/output retained after an exact weighted-median tie correction |

Reproduce with analyze.py --verify in citracer/experiments/path-description-fidelity-v1.
The illustrative examples do not define extra populations or new tests.
The implementation correction changes secondary profile values, not the
protocol or conclusions; details are in the experiment's IMPLEMENTATION_NOTES.md.
