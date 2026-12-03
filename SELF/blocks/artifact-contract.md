# Artifact Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: all binary/large outputs of experiments and runs.

## Principle

> **Git carries what you need to reason; the artifact store carries what you
> need to resume.**

Version control cannot hold checkpoints, tensors, or datasets. This contract
defines what lives where, and how the two reference each other — so that any
run can be audited from the repo alone, and resumed from the store alone.

## Two-tier layout

```
experiments/<exp-name>/          ← in git
└── runs/<run-id>/
    ├── config.yaml              ← resolved config (committed)
    ├── metrics.json             ← committed
    ├── provenance.json          ← committed
    ├── manifest.json            ← committed; hash-references artifacts
    └── plots/                   ← small SVG/PNG summaries (committed, < 1 MB)

artifacts/                       ← gitignored, content-addressed
├── datasets/<data-hash>/        ← frozen dataset versions (see /data)
├── checkpoints/<run-id>/        ← model weights, optimizer state
├── predictions/<run-id>/        ← eval outputs, large arrays
└── logs/<run-id>/               ← full training logs (stdout, tensors)
```

## Rules

### 1. What may be committed

Only text, small tables, and small summary plots. Hard limits:

- Individual file ≤ 1 MB
- Run directory (committed portion) ≤ 5 MB

Anything larger goes to `artifacts/` and is referenced by hash in the run's
`manifest.json`.

### 2. Content addressing

Every artifact entry in `manifest.json` records:

```json
{
  "path": "artifacts/checkpoints/<run-id>/model.safetensors",
  "sha256": "...",
  "size_bytes": 123456789,
  "kind": "checkpoint | dataset | predictions | log",
  "created": "<UTC timestamp>",
  "resumable": true
}
```

`resumable: true` means the artifact is sufficient to resume training or
inference without re-executing prior steps.

Hash mismatch on audit → the referenced claim is INVALID.

### 3. Datasets are frozen artifacts

A dataset version in `artifacts/datasets/<data-hash>/` is immutable. Any
change to data — even "fixing a label" — produces a new hash and a new
version. `provenance.json` references datasets only by hash; references by
name or path alone violate the reproducibility contract.

### 4. Retention

`keep: true` in EXP.md or manifest → artifact is protected.

Default retention: last N runs per experiment (configurable, default 5,
set in `ENV.md`) plus all runs referenced by an EVALUATION.md acceptance or
a MODEL-CARD.

Deletion only via the harness (`/experiment prune`), which updates
manifests and reports affected runs. Never delete by hand.

Deleting an artifact still referenced by a committed manifest is a contract
violation the auditor must flag.

### 5. No side channels

Artifacts must not be read from arbitrary paths (S3 buckets, local
`~/models`, random temp dirs) without being registered in the manifest. The
harness orchestrates and records — an artifact outside the manifest does not
exist for audit purposes.

### 6. Naming and identifiers

- Run IDs: `<UTC-timestamp>-<short-hash>` — unique, sortable, no renames.
- Experiment names: lowercase, hyphenated, stable once created.
- Dataset hashes: sha256 of the frozen content, hex-encoded.

## Violations

| Violation | Consequence |
|---|---|
| Committed file over size limit | Command refuses; instructs artifact path |
| Manifest hash mismatch | Referenced claim INVALID; auditor flags |
| Dataset mutated in place | BLOCK; new version required |
| Artifact referenced but missing | Audit CONCERNS or BLOCK depending on claim weight |
| Hand deletion of referenced artifact | Contract violation; auditor BLOCK |

## Rationale

The failure mode this contract prevents: an EVALUATION.md says "+3.1%
accuracy," the checkpoint was deleted, the dataset changed, and nobody can
establish what was true. Hashes make references permanent; manifests make
audits possible from git alone; retention rules make resumption possible from
the store alone.

## How it interlocks with reproducibility-contract.md

These two contracts are deliberately co-dependent, which is what makes them
strong as a pair:

- **Reproducibility references artifacts by hash** → so the artifact
  contract's content addressing is what makes provenance trustworthy.
- **Artifacts must be frozen to be referenceable** → so the reproducibility
  contract's data hashes are only meaningful if datasets never mutate.
- **The auditor is the enforcement point for both** — the tables of
  violations map directly onto the BLOCK/CONCERNS/PASS verdicts from the
  shared `audit-verdicts.md` contract.
