# CONTRACTS.md — openharness-ml contract registry

Two families of contracts live here:

- **Shared (vendored)** — semantics copied from `openharness` so the two
  factories interoperate. Header on each file: *"Shared contract — sync
  with openharness. Do not diverge."* Semantic changes belong upstream
  first, then re-vendor.
- **ML-specific (owned)** — contracts created for the model lifecycle.
  Owned by openharness-ml; do not sync to openharness.

## Shared contracts (vendored from openharness @ 2f101d2)

| Contract | File | Source upstream | Sync status |
|---|---|---|---|
| Gates | `SELF/blocks/gates.md` | `openharness/SELF/blocks/delivery-loop.md` (gate fields, met/waived/failed semantics) | vendored, semantics adapted (states renamed frame→decide) |
| Evidence bundle | `SELF/blocks/evidence-bundle.md` | `openharness/SELF/blocks/evidence.md` (ADR 0007) | vendored, adapted: a run dir IS the bundle |
| Loop | `SELF/blocks/loop.md` | `openharness/SELF/blocks/delivery-loop.md` (oracle-owned LOOP.md/state.json) | vendored, adapted: waves→runs, spec→EXP.md |
| Audit verdicts | `SELF/blocks/audit-verdicts.md` | `openharness` `review_delivery` + `delivery-auditor` protocol | vendored, adapted: findings → experiment claims |

Vendored files carry the do-not-diverge header. To re-sync: diff against
the upstream source paths above, port semantic changes, bump the sha
recorded here.

### Sync checking

`skills/contract_sync.py` verifies the vendored contracts mechanically.
Upstream has no literal counterpart files — the semantics live in
skills/agents — so sync is defined as *invariant preservation*: each
vendored contract maps (in `SELF/sync.json`) to the upstream files and
semantic markers it depends on. The checker verifies:

1. each vendored file still carries the do-not-diverge header,
2. each upstream source file exists,
3. each required marker (e.g. `- Before:`/`- Blocking:` gate fields,
   `sha256`/`manifest` in evidence.py, `AUDIT:` verdict tokens) is still
   present upstream,
4. reports whether upstream HEAD moved past the pinned sha (warning,
   not failure — review recommended).

Run it:

```bash
python3 skills/contract_sync.py            # uses ../openharness or $OPENHARNESS_HOME
python3 skills/contract_sync.py --json     # machine-readable
```

Exit 0 = in sync; exit 1 = drift detected (missing header, upstream
file, or marker); exit 2 = usage error. When upstream semantics change
deliberately, update the vendored file AND the markers in
`SELF/sync.json` in the same commit.

## ML-specific contracts (owned by openharness-ml)

| Contract | File | Status |
|---|---|---|
| Reproducibility | `SELF/blocks/reproducibility-contract.md` | owned — every run re-executable from config+provenance; no provenance → UNVERIFIED |
| Artifacts | `SELF/blocks/artifact-contract.md` | owned — git vs `artifacts/` split, content addressing, retention |
| Data | `SELF/blocks/data-contract.md` | owned — datasets frozen + content-hashed; split manifest + split hash; leakage checks; unhashed/unpartitioned data → UNVERIFIED |
| Evaluation | `SELF/blocks/evaluation-contract.md` | owned — `evaluation.json` (CI, corrected significance, slices, calibration); `EVALUATION.md` is a checked narrative; missing/stub record → RECORD blocked |
| Selection | `SELF/blocks/selection-contract.md` | owned — a candidate chosen as the best of K records K (`trials.json`), is corrected for K, and is confirmed on fresh data; a search without a `selection.json` → DECIDE→advance blocked |
| Budget | `SELF/blocks/budget-contract.md` | owned — per-run `cost.json` + derived ledger + `budget.json`; over cap without a waiver → DECIDE→advance blocked |

## Enforcement map

| Contract | Enforced at write time by | Independently verified by |
|---|---|---|
| Gates | `skills/oracle.py` (gate action + state guards) | `auditor` agent |
| Evidence bundle | `skills/run_experiment.py` (manifest/status) | `auditor` agent (hash/claim re-verify) |
| Loop | `skills/oracle.py` (sole writer of LOOP.*) | human review of LOOP.md render |
| Audit verdicts | `auditor` agent (writes AUDIT.md only) | `oracle.py finish` checks verdict/override |
| Reproducibility | `skills/env_capture.py` + `run_experiment.py` (UNVERIFIED marking; split-aware data clause; environment digest) + `skills/reproduce.py` (identity + tolerance check, `reproduction.json`) + `skills/oracle.py` (DECIDE→advance requires a `reproduced` verdict when `Reproduce: yes`) | `auditor` agent |
| Artifacts | `run_experiment.py` manifest registration; size limits documented | `auditor` agent (hash re-verify, missing-artifact flags) |
| Data | `skills/dataset.py` (freeze, split) + `skills/data_audit.py` (typed schema, near-dup, PII, integrity) | `auditor` agent (`data_audit.py --dataset` re-hash + split-guarantee recheck) |
| Evaluation | `skills/oracle.py` (EVALUATE→RECORD requires a valid `evaluation.json`) + `skills/evaluate.py` (writes the record) | `auditor` agent (JSON vs runs; split; within-noise demotion) |
| Selection | `skills/oracle.py` (DECIDE→advance / finish requires a valid `selection.json` when K > 1) + `skills/selection.py` (ledger + record) | `auditor` agent (K vs ledger/plan; fresh held-out confirmation) |
| Budget | `skills/oracle.py` (record validates `--cost` + derives the ledger; DECIDE→advance requires budget within cap unless waived) + `skills/budget.py` (reconciliation + `budget.json`) | `auditor` agent (ledger vs `cost.json`/`metrics.json`; cap vs waiver) |
