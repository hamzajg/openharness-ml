# Robustness Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every claim of model robustness in an `EVALUATION.md`, `MODEL-CARD.md`,
> or experiment verdict — who is helped, who is hurt, and on what distribution.
> Design record: `docs/adr/0004-robustness-and-shift.md`.

## Principle

> **A gain that hides a small-group collapse is not a gain, and a result
> measured on a shifted cohort is a result about a different population.**

`evaluation-contract.md` judges whether the *aggregate* delta clears noise.
This contract makes the *distribution the claim rests on* a recorded fact: an
uncertainty interval on every group, a worst-group guarantee judged against a
pre-registered floor, and a covariate-shift check against a reference cohort.

## Artifacts

- **`experiments/<name>/evaluation.json`** — gains a `robustness.worst_group`
  object and a top-level `shift` block, alongside the existing
  `slices` / `robustness`.
- **`artifacts/cohorts/<cohort-id>/cohort.json`** *(optional)* — a
  per-sample **cohort artifact** (`kind: cohort`): the reference distribution
  a claim is compared against. Registerable, hashed, referenced by id — the
  same two-tier rule as every other artifact (`artifact-contract.md`):

  ```jsonc
  {
    "schema": "openharness.cohort/1",
    "cohort": "cohort-train-2026-11",
    "dataset": "<compare.py dataset signature of the reference run>",
    "records": [
      {"key": "s0001", "features": {"region": "EU", "tenure": 4.2}}
    ]
  }
  ```

Absence is a recorded fact, never a silent gap: an experiment with no
predictions artifact reports `slices`/`worst_group` `not_applicable`; an
experiment with no declared reference reports `shift`
`{"not_applicable": "<reason>"}` — and `EVALUATION.md` says so explicitly.

## `robustness.worst_group` (P4.1)

```jsonc
"robustness": {
  "worst_group": {
    "field": "group", "value": "A", "metric": "accuracy",
    "delta": -0.06, "ci": [-0.11, -0.01], "n": 42,
    "floor": -0.02,           // from EXP.md ## Robustness; null if unstated
    "verdict": "below-floor"  // ok | below-floor | undetermined | not_applicable
  },
  "max_slice_gap": 0.09, "tolerance": 0.02,
  "regressed_slices": ["A"], "verdict": "below-floor"
}
```

Each `slices` row carries a bootstrap `ci` on its delta and a `verdict`
(`regressed` when the interval's upper bound is below `-tolerance`,
`improved` when its lower bound exceeds `+tolerance`, else
`within-tolerance`; `undetermined` when the group is too small — below
`--bootstrap-min-samples`, default 20).

## `shift`

```jsonc
"shift": {
  "reference": "cohort-train-2026-11",
  "threshold": 0.25,
  "features": [
    {"name": "region", "kind": "categorical", "psi": 0.41, "verdict": "shifted"},
    {"name": "tenure", "kind": "continuous",  "psi": 0.03, "verdict": "stable"}
  ],
  "verdict": "shifted"        // shifted | stable | not_applicable:<reason>
}
```

## Rules

### 1. Every group carries an interval (P4.1)

A subgroup delta is a statistic over the held-out samples, not the seed
count. Each group's delta gets a percentile-bootstrap confidence interval
(deterministic seed, `--bootstrap N`, default 1000). A group below
`--bootstrap-min-samples` per side is `undetermined` — never silently called.

### 2. The worst group is the headline, against a floor (P4.1)

`robustness.worst_group` is the group (over single slices **and** their
declared intersections) with the lowest direction-of-interest interval lower
bound. Its `floor` comes from `EXP.md` `## Robustness`, authored **before**
the run. `verdict` is `below-floor` when that bound is under the floor;
`ok` when it clears it or no floor was stated (recorded, but not gated).

### 3. The cohort is checked

When a reference cohort is declared, `evaluate.py` compares the evaluation
cohort's (the evaluated run's cohort or predictions artifact) covariate
distribution to it, per declared feature, by the population stability index
(PSI). A feature is `shifted` beyond `--shift-threshold` (default 0.25); the
block's `verdict` is `shifted` if any feature is. The reference cohort's
dataset signature must match the evaluated run's (`compare.py`).

### 4. The robustness plan is pre-registered (P4.1/P4.3)

`EXP.md` `## Robustness` declares the worst-group floor, the shift features,
the reference cohort, and the threshold before the run. `evaluate.py` reads
it; the oracle refuses DECIDE→advance when a plan is declared but the
`evaluation.json` carries no `worst_group` verdict and no `shift` block.

## Violations

| Violation | Consequence |
|---|---|
| Group below its pre-registered floor | `worst_group.verdict: below-floor`; CONCERNS/BLOCK |
| A group called `regressed` with no interval (too few samples) | must be `undetermined` |
| Declared robustness plan with no `worst_group`/`shift` recorded | DECIDE→advance refused |
| Evaluation cohort materially shifted from the declared reference | `shift.verdict: shifted`; CONCERNS/BLOCK |
| Reference cohort signature ≠ evaluated run's | INCOMPARABLE; not a robustness claim |

## Rationale

The failure this contract prevents: a candidate improves the aggregate and
every large slice; the one small slice that collapsed is dismissed as noise
*because it has no interval*; and the evaluation cohort turns out to be
materially shifted from the population the claim is about. Every stage is
honest; the composition reports a robust result about a distribution nobody
checked. Intervals, a worst-group floor, and a shift check make robustness a
measured, reviewable object.

## How it interlocks

- **evaluation-contract.md** — this contract extends its `robustness` block;
  the aggregate verdict is unchanged, the *distribution* claim is added.
- **data-contract.md** — the shift reference cohort and the evaluated run
  share a dataset signature (content + split hash); a differing signature is
  INCOMPARABLE.
- **artifact-contract.md** — the cohort artifact is a registered, hashed,
  `kind: cohort` artifact; an unregistered cohort does not exist for audit.
- **selection-contract.md** — a searched-and-confirmed result still faces the
  same robustness floor; confirmation does not exempt it.
- **audit-verdicts.md** — the `auditor` reconciles the floors with the runs,
  matches the reference signature, and never lets a small group be called.
- **gates.md** — carries `G8 — Robustness & shift recorded`.

## Implementation status

- **P4.1** — bootstrap per-group intervals + `worst_group` guarantee
  (`robustness-contract.md`, `EXP.md` `## Robustness`, `evaluate.py`
  `--bootstrap` group CIs, `worst_group` with floors from `EXP.md`, the
  `robustness.verdict` vocabulary). Shipped.
- **P4.2** — cohort artifact + shift detection (`kind: cohort`,
  `evaluate.py --shift-reference` / `--shift-features` PSI, the `shift`
  block, `not_applicable` + reason when absent). Shipped.
- **P4.3** — pre-registration, gate, and wiring (oracle `robustness_ready`
  guard, gate `G8`, `evaluate.py --check` robustness validation,
  `/eval` + experiment-analyst + auditor consume the blocks). Shipped.
