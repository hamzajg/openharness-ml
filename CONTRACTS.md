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

## ML-specific contracts (owned by openharness-ml)

| Contract | File | Status |
|---|---|---|
| Reproducibility | `SELF/blocks/reproducibility-contract.md` | owned — every run re-executable from config+provenance; no provenance → UNVERIFIED |
| Artifacts | `SELF/blocks/artifact-contract.md` | owned — git vs `artifacts/` split, content addressing, retention |

## Enforcement map

| Contract | Enforced at write time by | Independently verified by |
|---|---|---|
| Gates | `skills/oracle.py` (gate action + state guards) | `auditor` agent |
| Evidence bundle | `skills/run_experiment.py` (manifest/status) | `auditor` agent (hash/claim re-verify) |
| Loop | `skills/oracle.py` (sole writer of LOOP.*) | human review of LOOP.md render |
| Audit verdicts | `auditor` agent (writes AUDIT.md only) | `oracle.py finish` checks verdict/override |
| Reproducibility | `skills/env_capture.py` + `run_experiment.py` (UNVERIFIED marking) | `auditor` agent |
| Artifacts | `run_experiment.py` manifest registration; size limits documented | `auditor` agent (hash re-verify, missing-artifact flags) |
