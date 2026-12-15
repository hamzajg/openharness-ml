# Reproducibility Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every run produced under this harness.

## Principle

> **A run that cannot be re-executed from its recorded configuration is not
> evidence. It is an anecdote.**

Every claim of model performance in an EVALUATION.md, MODEL-CARD.md, or
experiment verdict must trace to at least one run that satisfies this
contract. Runs that do not are marked **UNVERIFIED** and cannot support any
claim, decision, or acceptance.

## Required provenance

Every run directory MUST contain a complete `provenance.json` produced by
`skills/env_capture.py` at run start, containing:

### 1. Code identity
- `git_sha`: full commit SHA of the working tree at run start
- `git_dirty`: boolean + `git diff` hash if uncommitted changes were present
  (a dirty-tree run is allowed but must be flagged)
- `entrypoint`: the exact command executed

### 2. Determinism
- `seeds`: one seed per source of randomness — `python`, `numpy`, `framework`
  (torch/tf/jax), and any dataloader/shuffle seeds
- `deterministic_flags`: e.g. `torch.use_deterministic_algorithms`,
  `TF_DETERMINISTIC_OPS`, cudnn benchmark/deterministic settings
- If full determinism was not achievable (e.g., multi-GPU nondeterministic
  kernels), record `nondeterminism_note` explaining which component and why.

### 3. Environment
- `python_version`
- `packages`: exact versions of the framework(s) and all training-relevant
  dependencies (torch, transformers, peft, optuna, etc.)
- `cuda_version`, `driver_version`, `gpu_name`, `gpu_count`
- A resolvable lock reference when available (`pip freeze` hash, conda env
  export hash, or lockfile path in the run directory)

### 4. Data identity
- `dataset_refs`: for every dataset consumed — name, the split(s) consumed
  (`train`/`val`/`test`), the content hash from its data contract, and the
  split hash (`split_sha256`) of the partition used (see `/data`,
  `data-contract.md`)
- `preprocessing_hash`: hash of the preprocessing/transforms code path
- A run that consumes no data must say so explicitly (`EXP.md`: `## Data — none`)

### 5. Configuration
- `config`: the full resolved configuration (all hyperparameters, all
  overrides applied), not a pointer to a mutable file. `config.yaml` is
  copied into the run directory at start; mutating it afterwards is a
  contract violation.

## Verification rules

- `skills/run_experiment.py` refuses to mark a run COMPLETE without all five
  sections populated. Missing sections → run is marked `UNVERIFIED`.
- The `auditor` agent spot-checks reproducibility by confirming that the
  recorded SHA, data hashes, and config resolve to real, existing objects.
- A reproducibility *re-run* (same SHA, same seed, same data hash) that
  deviates from the recorded metrics by more than the recorded
  `nondeterminism_tolerance` (default: exact match; nonzero values must be
  justified in EXP.md) invalidates the original run's claims.

## Violations

| Violation | Consequence |
|---|---|
| Missing/incomplete provenance | Run is UNVERIFIED; cannot support claims |
| Config edited after run start | Run is INVALID; auditor must flag |
| Unhashed dataset | BLOCK on the experiment's GATES |
| Dirty git tree unflagged | CONCERNS in audit |
| Reproduction mismatch beyond tolerance | Original claims invalidated; escalate |

## Rationale

ML results fail silently: same code, different environment, different data
ordering, different hardware → different numbers. This contract makes
reproduction a *recorded property at run time*, not a reconstruction effort
after the fact. Reconstruction is guesswork; capture is cheap.
