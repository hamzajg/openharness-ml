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
- A reproducibility *re-run* that deviates from the recorded metrics by more
  than the recorded tolerance invalidates the original run's claims. The
  re-run is verified by `skills/reproduce.py`, which writes
  `reproduction.json` — see *Reproduction verification* below.

## Reproduction identity (P5.1)

A *reproduction identity* is the tuple that must match for one run to be a
re-run of another. It is derived on demand from each run's
`provenance.json` (one source of truth — never duplicated on disk):

- `code_sha` (and `code_diff_hash` when the tree was dirty)
- `seeds` and `deterministic_flags`
- `environment_hash` — the environment digest (below)
- `preprocessing_hash`
- `config_sha256`
- one `{name, content_sha256, split_sha256}` entry per dataset consumed

Two runs are the *same experiment* only when every key agrees. A mismatch
is `incomparable` and is reported key-by-key — never silently compared.

### Environment digest (P5.1)

`skills/env_capture.py` records `environment.environment_hash`: a `sha256`
over the python version, the sorted `{package: version}` map, and the
CUDA/driver/GPU names. It is recorded on every run and is not fatal when the
environment is sparse. Two runs whose `environment_hash` differ ran in
different environments — a recorded fact, not something a reader has to
reconstruct. The digest is *additional* recorded detail; it is not part of
`provenance_complete`, so capture completeness is unchanged.

## Reproduction verification (P5.2)

`skills/reproduce.py` compares a reproduction run against the run a claim
rests on:

```bash
python skills/reproduce.py --exp <name> --run <repro-id> --of <original-id> \
       [--repo-root .] [--tolerance <δ>]
```

- Identity mismatch → verdict **incomparable** (differing keys recorded).
- Identity match, then compare the shared numeric metrics: a metric deviates
  when `|repro − original| > tolerance`. Tolerance resolution order:
  `--tolerance`, else `Reproduction tolerance` in `EXP.md ## Reproducibility`,
  else the `nondeterminism_tolerance` under Success criteria, else **0
  (exact)**.
- Any metric beyond tolerance → **deviated**; every metric within tolerance →
  **reproduced**.
- The verdict is written to
  `experiments/<exp>/runs/<repro-id>/reproduction.json` (schema
  `openharness.reproduction/1`). Exit codes: `0` reproduced · `1` deviated ·
  `3` incomparable · `2` usage/data error.

A `deviated` or `incomparable` reproduction is a first-class finding: the
original run's claims are invalidated until reconciled.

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

## Implementation status

- **P5.1** — environment digest + pre-registration scaffolding
  (`env_capture.py` `environment.environment_hash`; `EXP.md`
  `## Reproducibility`; `GATES.md` `G9`; this contract records the
  reproduction identity tuple and the tolerance semantics). Shipped.
- **P5.2** — `reproduce.py` + `reproduction.json` (identity derivation,
  per-metric deviation against the declared tolerance, the
  `reproduced | deviated | incomparable` verdicts and exit codes). Shipped.
- **P5.3** — oracle guard, gate, and wiring (`reproducibility_ready`, gate
  `G9`, `evaluate.py --check`, `/eval` + experiment-analyst + auditor).
  Shipped.
