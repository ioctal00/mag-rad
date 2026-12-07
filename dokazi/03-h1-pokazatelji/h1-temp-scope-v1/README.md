# H1 temp-scope control

Read REPORT.md for the finding, PROTOCOL.md for the fixed retrospective
comparison, and results/summary.csv in the evidence package for all counts
and margin statistics. Source repository files contain no raw experiment data.

The final-evidence package h1-temp-scope-v1 is self-contained: 72 measured
trace and source-bundle copies, frozen original numerical code, original B
decisions/folds, per-capture measures, all control decisions and file hashes.
It requires Python 3.10+ and its standard library, no DB or source repositories.

From the completed package:

```sh
sha256sum --quiet -c SHA256SUMS
python3 -I -B control.py --replay . --output /tmp/h1-temp-scope-replay
diff -qr results /tmp/h1-temp-scope-replay
```

Use a new output directory. SHA256SUMS verifies retained files, including the
numerical code; replay rechecks traces and bundles, original plan witnesses,
root counters and exact original B results before recomputing the controls.
To build a new package from its original frozen parent:

```sh
python3 -I -B control.py --source-package <h1-physical-transfer-v2> --output <new-package>
```

This command generates inputs and results but does not copy the editorial
REPORT/README or seal hashes. Those are added after review. Test-only dependency:
pytest. No source package is ever overwritten.
