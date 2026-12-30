# Accounting and Diff closed-loop evidence

This directory contains a compact projection of the final 500-state accounting
corpus. It is not another experiment campaign. The selection pins three declared
before/after comparisons and one same-state repeat control already present in the
audited dataset.

The four cases close a practical review loop:

```text
observed symptom -> declared intervention -> typed physical change -> claim boundary
```

The cases cover regional pushdown, regional `work_mem`, repartition-to-colocated
execution, and timing variation without a physical change. Each result-compatible
state has two retained captures. Every generated claim links to the canonical
trace checksum and artifact reference in `trace-index.csv`.

## Reproduce

Run from the Citracer repository against the compact merged dataset:

```bash
python3 scripts/build_accounting_diff_evidence_pack.py \
  /path/to/merged-analysis \
  experiments/accounting-diff-closed-loop-v1/selection.json \
  --output-dir experiments/accounting-diff-closed-loop-v1
```

The command verifies the dataset identity, result contracts, state eligibility,
repeat-stable morphology, support from both retained states, selected metric
availability, retained trace references, and the negative-control invariants. It
then regenerates:

- `REPORT.md`: short reviewer-facing interpretation;
- `episode-summary.csv`: one row per selected case;
- `evidence.json`: complete selected accounting and diff evidence;
- `trace-index.csv`: capture, SQL, result and trace checksums;
- `provenance.json`: compact input and source-shard checksums;
- `SHA256SUMS`: integrity list for the generated pack.

The pack does not copy raw traces and does not contain machine-specific absolute
paths. Runtime is retained as descriptive context; no output attributes a share
of runtime change to one accounting delta.
