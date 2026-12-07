# Source-referenced temp localization validation

This is a retrospective validation of the existing accounting/diff implementation,
not an H2/H3 experiment. Reference extraction is independent of accounting and diff
code. It shares collector events with the system under test, so it does not validate
the entire instrumentation chain independently. No model is fitted.

## Population and selection

Audit all 1,000 original captures, their 126 declared intervention pairs and 500
same-state repeat pairs. Pair repetition 1 with 1 and 2 with 2, never cross-product
repetitions. Retain source-unavailable cases in coverage, not numerical accuracy.

Also use all 240 already collected `reference-mixture-campaign-v1` captures, across
eight SQL families. Their raw node hooks are retained. This extension is selected
for raw-source availability and configuration coverage, before computing diff
outcomes, not for earlier eligibility, spill labels, cluster assignments or wins.
Within the same question, phase, volume, network and placement context, compare
single worker/regional memory changes, high/high to low/low, and opposite memory
settings. Selection uses the configuration manifest, not measured temp. The exact
capture and pair manifests, including gaps, are produced by `inventory.py`.

The source collections remain distinct in results. The 240 states are not 240 SQL
families. Many comparisons share endpoints. Report families, states, captures and
pairs separately, with results by family. No significance test over statement rows.
Coverage of change types is empirical, not guaranteed by a low-memory label.

## Reference

Read `capture/nodes/distributed-capture.json[.gz]` and per-node
`postgres-hook-events.json[.gz]` directly. Do not read execution-account values,
diffs, diagnostic metrics, derived feature tables or model labels into reference.
Node/region/role comes from the distributed capture manifest. Match selected hooks
to the capture's trace identity. Require complete collection, no observed transport
loss, buffer instrumentation and target-backend block size for numerical reference.
Hash every input actually used and validate raw hook bytes against capture hashes.

For a root statement s, let n(s) be its `Temp Written Blocks` and b(s) its effective
`block_size`. T(s) = n(s)b(s). Do not multiply by loops or add inclusive child counters.
Do not interpret cumulative written bytes as peak disk occupancy, memory deficit or
runtime cause. Missing fields, ambiguous identity and absent sources stay unknown.

Keep three separate reference resolutions:

1. Worker SQL root: node, region, regional SQL source hash and FDW cursor, worker SQL
   source hash. PID/sequence/backend start identify and deduplicate source events
   within one capture only. Duplicated cross-capture keys are ambiguous, not first-match.
2. Worker total: sum deduplicated, non-overlapping task roots on that worker.
   Preserve member identities and coverage. Coordinator-local tasks never enter it.
3. Regional SQL root: node, region, exact source hash and FDW cursor. Keep local
   coordinator tasks separately as evidence, not added to an inclusive root.

Worker-to-regional linking uses same-region raw global PID only when one regional
FDW root matches. That root must have a recorded FDW cursor and nonempty source SQL
hash. Auxiliary coordinator statements without a cursor stay separately recorded,
not extra FDW branches. The SHA-256 of empty text is not a valid SQL identity.
Incomplete FDW candidates remain in parent selection and therefore cannot create
false uniqueness by being discarded. Only `statement_kind=statement` with no
cursor is positively identified as auxiliary. Complete FDW identity requires a
positive integer cursor (not Boolean), a valid nonempty SHA-256, and a consistent
statement kind. This source-informed amendment follows adversarial review before
any diff scoring. Reference development versions v1-v5 remain preserved and are
not evaluation outcomes. Ambiguous links stay unknown. No chronological guesses.
Do not invent zero for a worker or statement absent from the recorded population.
Compare numerical deltas only at common, fully observed scopes. List one-sided and
unknown scopes separately. Require same SQL/data context for controlled contrasts,
and report result-signature compatibility rather than assume it from configuration.
Reject dependent attribution if GAC identity evidence fails source quality or hash
validation. Check complete recorded ancestry for nested selected worker roots,
including intermediate events not selected as measurements. Missing ancestry with
multiple selected roots on the same backend is unknown, not assumed nonoverlap.

## System under test and separate resolutions

Freeze source version/hashes before the first evaluation. Use existing raw diff
measurement output, not its headline or top-six narrative changes.

The static capability review identifies worker `temp_bytes` entity totals and
regional matched-statement `temp.written_blocks`, but no general worker-root
statement matching output. Evaluate worker totals and regional statements at their
actual resolution. Count changed worker statements without an identity-bearing
counterpart as unresolved at statement resolution, even when the worker total is
correct. This is a tested scope limitation, not an excuse to drop those changes.

Compare blocks with blocks for regional outputs, then convert to bytes only when
both block sizes are known and equal. Different block sizes forbid the conversion
shortcut. The reader must not reconstruct a missing diff result using source values.
Regional execution IDs may locate the already reported diff result, but correctness
of its identity must be checked against source node/hash/cursor, not assumed.

## Outcomes

For each known nonzero reference delta, assign exactly one outcome: exact location,
direction and integer delta, wrong value/direction, missing, or explicit unresolved/
coarser scope. Wrong-location claims produce a missed expected change and a separate
extra claim at the wrong location. Count extras only when reference there is complete,
otherwise uncheckable. Count unchanged reference scopes and any spurious changes too.

Accuracy denominator includes every known reference change, not just answered ones.
Zero denominator is not 100%. Report unknown-reference and one-sided counts alongside
accuracy. Sum-neutral relocation is a measured example only if totals are exactly
equal, no tolerance selected afterwards. Preserve different-total relocations as such.

Full correctness in a stated resolution requires no wrong, missing or unresolved
reference changes and no unsupported extra changes there. Missing pattern types
limit scope. The experiment may finish with failures or limited coverage, not only
with a pass. Do not amend the engine silently during validation. Preserve baseline
outputs if a later authorized repair is made.

## Ordering and checks

Inventory and this protocol precede diff scoring. Freeze reference JSONL and its
SHA-256 before evaluating. Unit tests cover known zero, missing block size/counter,
wrong node, duplicate keys, nested roots, transport loss, changed values and an
intentionally faulty prediction. Manually inspect one case of each observed change
type. A second agent critically reviews the reader and scoring before final reporting.

P3 is conditional. A missing worker-statement diff capability is not repairable by
more SQL. New capture is justified only by a named source/pattern gap that would
actually test existing capability. Follow PLAN-05's pilot and pre-start approval
gate if necessary. Do not expand collectors, templates or models for this validation.

Report one compact table, a real before/after diagram and limits. Retain detailed
data, hashes, tests, code and an offline reproduction command in the evidence package.
