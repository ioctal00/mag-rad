# CITUS EXCHANGE: bounded H1 readout

Six existing captures only: original T09/T10 and both repetitions of the
already selected r3w2s32 reshuffle-memory pair. No SQL/network/full-corpus run.

| State | Rep | Target file B | Remote file B | Remote share |
| --- | ---: | ---: | ---: | ---: |
| T09 | 1 | 39844032 | 19922016 | 0.5 |
| T10 | 1 | 39840504 | 19920252 | 0.5 |
| 15-reshuffle-low-memory | 1 | 31483128 | 22430532 | 0.712461989164482 |
| 15-reshuffle-low-memory | 2 | 31483128 | 19964812 | 0.6341432147402888 |
| 16-reshuffle-high-memory | 1 | 31483128 | 19964812 | 0.6341432147402888 |
| 16-reshuffle-high-memory | 2 | 31483128 | 20570912 | 0.6533947960952292 |

Technical rows above sum three disjoint regional scopes; they are not three repetitions.
scopes.csv retains each region/result-set/input and its endpoint concentration.
states.csv contains medians AND ranges; pairs.csv retains both signed historical effects.
events.csv counts each measured batch once; fragments.csv retains unknown producer operands.
fanout.csv preserves endpoint identities; placement.csv compares every historical placement key.
data/results.json retains raw lineage/pointers and original versus replay witness status.
manifest.json lists checked source hashes and generated output hashes.

T09/T10 jointly change partition count and destinations. No clean intensity invariance claim.
Historical placement changes in both repetitions, whose locality effects have opposite signs.
Producer bytes/rows and TCP bytes remain unknown. Local retrieval is not network traffic.
No independent H1 confirmation, causal memory claim or normalization superiority follows.

Reproduce from workspace (output must be a fresh directory inside the owned evidence path):

```bash
python3 -B citracer/experiments/h1-macro-v1/citus_exchange_h1_readout.py --output master-regimes-infra/generated/final-evidence/h1-macro-v1/analysis/citus-exchange-h1-v1/replay-01
python3 -B -m unittest discover -s citracer/experiments/h1-macro-v1 -p test_citus_exchange_h1_readout.py -v
```
