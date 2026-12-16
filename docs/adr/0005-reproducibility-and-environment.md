# ADR 0005 — Reproducibility & environment verification

Status: proposed · 2026-12-16 · relates to
`SELF/blocks/reproducibility-contract.md`,
`SELF/blocks/templates/EXP.md`, `SELF/blocks/templates/GATES.md`,
`commands/eval.md`, `agents/experiment-analyst.md`, `agents/auditor.md`,
`skills/env_capture.py`, `skills/run_experiment.py`, `skills/oracle.py`,
`skills/evaluate.py`, `CONTRACTS.md`

## Context

`reproducibility-contract.md` already requires every run to record a
`provenance.json` with five sections — code identity, determinism (seeds +
flags), environment (python/packages/CUDA), data identity (content + split
hashes), and the frozen config — and `run_experiment.py` marks a run
`UNVERIFIED` when any of the five is empty. That is good *capture*.

But capture is where it stops. Three promises in the contract are never kept
by any code:

- **"A reproducibility *re-run* … that deviates … invalidates the original
  run's claims."** Nothing produces a reproduction, defines what "same run"
  means, or compares the two. The rule is prose with no enforcement point, so
  a claim can stand on a run nobody re-executed.
- **"Same environment."** `provenance.json` records package versions and GPU
  names as a blob, but there is no *digest* of the environment. Two runs
  cannot be compared field-by-field without a human eyeballing two JSON
  files, so environment drift — a silently upgraded `torch`, a different
  CUDA — is invisible.
- **"`nondeterminism_tolerance` (… nonzero values must be justified in
  EXP.md)."** The field is in the `EXP.md` template and referenced by the
  contract, but no skill reads it. A declared tolerance changes nothing.

The failure this invites: two runs differ in their `metrics.json`, the
difference is attributed to the change under study, and the actual cause is
that one ran on `torch 2.4.0` and the other on `2.5.0` — same code SHA, same
seed, different numbers, and no stage in the loop can see it. Every section
is honest; nothing composes them into "these two runs are the same
experiment", and nothing ever re-executes to check.

### What expert practice requires

Reproducibility auditing (the ML-reproducibility checklist literature,
environment-pinning practice, and CI re-run gates) converges on four rules.

1. **Pin and digest the environment.** "Same packages" must be a hash, not a
   reading exercise — so an environment is comparable and drift is
   detectable.
2. **Define the reproduction identity explicitly.** The tuple that must match
   for a re-run to be a reproduction of a result: code SHA (and dirty diff),
   seeds, environment, data (content + split + preprocessing), and config.
3. **Actually re-run and compare against a declared tolerance.** A
   reproduction is a `metrics.json` that deviates by no more than the
   experiment pre-registered — 0 (exact) unless justified.
4. **Fail loudly on drift.** A reproduction beyond tolerance, or an identity
   that does not match, is a first-class finding that invalidates the claim,
   not a footnote.

## Decision

Extend the reproducibility contract from *capture* to *verification*: a
stdlib digest of the environment in `provenance.json`; a `reproduction.json`
artifact produced by a new `skills/reproduce.py` that compares a
reproduction run against the run a claim rests on; an oracle guard that
refuses DECIDE→advance on a declared-but-unverified reproduction; a new gate
`G9`; and an `EXP.md ## Reproducibility` section. Stdlib only, deterministic,
no network — the same shape as the rest of the harness.

### 1. Environment digest

`env_capture.build_provenance` records `environment.environment_hash` — a
`sha256` over a canonical subset of the environment section: python version,
the sorted `{package: version}` map, and the CUDA/driver/GPU names. The
digest is computed from whatever is present (an empty package map still
yields a stable hash), recorded always, and never fatal. Two runs whose
`environment_hash` differ ran in different environments — a recorded fact,
not a claim a reader has to reconstruct.

`provenance_complete` is unchanged: the digest is *additional* recorded
detail, not a new gate on capture, so existing runs and the UNVERIFIED rule
are untouched.

### 2. The reproduction identity

A *reproduction identity* is the tuple that must match for one run to be a
re-run of another. `reproduce.py` derives it from each run's existing
`provenance.json` (no duplicated state on disk):

```jsonc
{
  "code_sha": "<git_sha>",
  "code_diff_hash": "<git_diff_hash or null>",
  "seeds": {"python": 1, "numpy": 1},
  "environment_hash": "<environment.environment_hash>",
  "preprocessing_hash": "<data.preprocessing_hash>",
  "config_sha256": "<config.sha256>",
  "data": [{"name": "…", "content_sha256": "…", "split_sha256": "…"}]
}
```

Two runs have the same identity when these agree. A mismatch is
`incomparable` — reported field-by-field (which key differs), never silently
compared, exactly as a dataset-signature mismatch is INCOMPARABLE in
`evaluation-contract.md`.

### 3. `reproduce.py` and `reproduction.json`

A new skill `skills/reproduce.py` compares a reproduction run against the
run a claim rests on:

```
python skills/reproduce.py --exp <name> --run <repro-id> --of <original-id> \
       [--repo-root .] [--tolerance <δ>]
```

- Compute both identities. On mismatch → verdict **incomparable**, recording
  the differing keys; exit distinct from a deviation (see below).
- On match, compare the shared numeric metrics in each `metrics.json`. A
  metric deviates when `|repro − original| > tolerance`. The tolerance is
  `--tolerance` if given, else `Reproduction tolerance` from `EXP.md`
  `## Reproducibility`, else the `nondeterminism_tolerance` declared under
  Success criteria, else **0 (exact)**. Any deviation beyond tolerance →
  verdict **deviated**; every metric within tolerance → **reproduced**.
- Write `experiments/<exp>/runs/<repro-id>/reproduction.json` (schema
  `openharness.reproduction/1`), the recorded artifact:

```jsonc
{
  "schema": "openharness.reproduction/1",
  "experiment": "<name>",
  "original": "<run-id>", "reproduction": "<run-id>",
  "identity_match": true,
  "identity_diff": [],              // differing keys when identity_match is false
  "tolerance": 0.0,
  "metrics": [
    {"metric": "accuracy", "original": 0.851, "reproduction": 0.850, "delta": -0.001, "verdict": "within"}
  ],
  "verdict": "reproduced"           // reproduced | deviated | incomparable
}
```

Exit codes: `0` reproduced · `1` deviated · `3` incomparable · `2`
usage/data error. A `deviated` or `incomparable` reproduction is a
first-class finding: the original run's claims are invalidated until
reconciled (`reproducibility-contract.md` Violations).

### 4. Pre-registration in `EXP.md`

`EXP.md` gains a `## Reproducibility` section:

```markdown
## Reproducibility
- Reproduce: yes                         # require a reproduction run before advancing
- Reproduction tolerance: 0.0            # per-metric |Δ| tolerance; default exact
- Reproduction of: candidate             # the run the claim rests on: run-id or "candidate"
```

`Reproduce: no` (or "none") records the gap without gating — the same
"recorded, but not gated" rule the robustness floor uses. `reproduce.py`
reads the tolerance from here; the plan is authored **before** the run, so
the tolerance is committed rather than chosen after seeing a deviation.

### 5. Oracle, gate, and wiring

- `reproducibility_ready(expd)` mirrors `evaluation_ready` / `selection_ready`
  / `robustness_ready`: when `EXP.md` declares `## Reproducibility` with
  `Reproduce: yes`, the run a claim rests on must carry a
  `reproduction.json` whose `verdict` is `reproduced` — or an explicit
  `not_applicable` reason. Absent a declared plan (or `Reproduce: no`) the
  guard is a no-op.
- `oracle.py decide --outcome=advance` and `oracle.py finish
  --outcome=advance` require it, alongside `evaluation.json`,
  `selection.json`, and the robustness blocks. `iterate`, `escalate`, and
  `stop` are unaffected.
- A new gate **`G9 — Reproduction verified`** (Before: decide;
  Check: `file:experiments/<name>/runs/<run>/reproduction.json`) gives
  operators a hook.
- **`evaluate.py --check`** validates a reproduction line in `EVALUATION.md`
  (the verdict, or `not applicable`) when the plan is declared.
- **`experiment-analyst`** cites the reproduction verdict alongside the run;
  **`auditor`** gains a "Reproducibility check" (re-derive the identity,
  re-hash the environment, confirm the reproduction verdict and tolerance
  reconcile with `EXP.md`, and flag environment drift between compared runs).

### 6. `env_capture.py` stays the capture tool

`env_capture.py` records; `reproduce.py` verifies. The digest is produced at
capture time so nothing has to be recomputed later, but the comparison and
its verdict live in one new skill. Keeping capture and verification separate
is the same split `compare.py` (quick) vs `evaluate.py` (recorded) already
draws.

## Alternatives considered

- **Store the full identity object in `provenance.json`.** Rejected: it
  duplicates five existing fields and can drift from them. The identity is
  derived on demand from provenance, so there is one source of truth.
- **Compare runs with `compare.py`.** Rejected: `compare.py` compares
  *different* configurations and reports deltas; a reproduction must first
  assert the runs are the *same*, then check a deviation against a declared
  tolerance. Different question, different artifact.
- **Make a reproduction mandatory for every run.** Rejected: it doubles
  compute for every run and most runs are not claim-bearing. Gated-but-
  explicit (`Reproduce: yes` in the plan) makes the gap visible without
  doubling cost, exactly as the cohort down-weight in ADR 0004.
- **Compare environments informally (the auditor eyeballs the JSON).**
  Rejected: an eyeball does not scale and misses a single bumped transitive
  dependency. A digest makes "same environment" a discrete, recorded fact.
- **Require `environment_hash` in `provenance_complete`.** Rejected as a
  breaking tightening: existing COMPLETE runs would flip to UNVERIFIED. The
  digest is recorded always and used by the reproduction identity; capture
  completeness is unchanged.
- **Float-deviation tolerance set by the harness, not the experiment.**
  Rejected: the acceptable numerical drift is domain- and model-specific;
  the experiment must pre-register it, or state exact. A harness default
  would silently bless a tolerance nobody chose.

## Consequences

- `openharness-ml` gains one field (`environment.environment_hash`), one
  skill (`reproduce.py`), one artifact kind (`reproduction.json`), one gate
  (`G9`), an `EXP.md` section (`## Reproducibility`), and a tightened oracle
  DECIDE/finish guard.
- A result can no longer rest on a run nobody re-executed when its plan said
  it must: the reproduction verdict travels with the claim, and a deviation
  invalidates it.
- Environment drift between two compared runs becomes a recorded mismatch
  rather than an invisible confound.
- Experiments that declare `Reproduce: yes` will spend the extra run — the
  intended cost, and the point. An experiment with no `## Reproducibility`
  section (or `Reproduce: no`) is unchanged.
- The environment digest and the identity comparison are a few dozen stdlib
  lines; cost is bounded: deterministic, no network, no new runtime module.

## Phases

1. **P5.1 — environment digest + pre-registration scaffolding.**
   `environment.environment_hash` in `env_capture.build_provenance`; the
   `## Reproducibility` section in the `EXP.md` template; the `G9` stub in
   the `GATES.md` template; the contract records the identity tuple and the
   tolerance semantics. Tests: the digest is stable across identical
   environments and changes when a package version, python version, or GPU
   name changes; a plan-less `EXP.md` leaves reproduction a no-op.
2. **P5.2 — `reproduce.py` + `reproduction.json`.** The identity derivation,
   the per-metric deviation check against the declared tolerance, the
   `reproduced | deviated | incomparable` verdicts, the artifact, and the
   exit codes. Tests: identical runs → `reproduced`; a metric beyond
   tolerance → `deviated`; an identity mismatch (seed / package / data) →
   `incomparable`; a nonzero declared tolerance accommodates a small drift.
3. **P5.3 — oracle guard, gate, and wiring.** `reproducibility_ready` for a
   declared `Reproduce: yes` plan; gate `G9`; `evaluate.py --check` validates
   the reproduction line; `commands/eval.md`, `experiment-analyst`, and
   `auditor` consume the verdict. Tests: advance refused without a
   `reproduced` verdict when the plan is declared; `--check` flags a missing
   reproduction line; `G9` blocks DECIDE; `Reproduce: no` is a no-op.

Each phase lands on a `chore/*` branch as its own PR per the loop-state/PR
convention.
