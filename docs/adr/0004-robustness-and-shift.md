# ADR 0004 — Robustness & distribution shift

Status: proposed · 2026-12-16 · relates to
`SELF/blocks/robustness-contract.md`,
`SELF/blocks/evaluation-contract.md`,
`SELF/blocks/artifact-contract.md`,
`SELF/blocks/templates/EXP.md`, `SELF/blocks/templates/GATES.md`,
`commands/eval.md`, `agents/experiment-analyst.md`, `agents/auditor.md`,
`skills/evaluate.py`, `skills/compare.py`, `skills/oracle.py`

## Context

ADR 0002 made a single evaluation honest about *noise*: `evaluate.py`
reports an interval, an effect size, a Holm-corrected p across metrics, a
per-slice breakdown, and a `robustness` block. Three assumptions in that
work are now the weakest links.

- **Slices have no uncertainty.** `compute_slices` reports each slice's
  mean delta over the held-out samples and flags a regression beyond
  `--slice-tolerance`. A "regressed" slice with six samples and one with
  six thousand read identically: there is no interval on the slice delta and
  no test, so a small-group swing is indistinguishable from a real subgroup
  failure.
- **Robustness is a string, not a guarantee.** `robustness.verdict` is
  `slice-regression` or `ok`; there is no first-class *worst-group* object
  carrying a lower bound and a declared floor. "Non-inferior across slices"
  is stated in prose (`commands/eval.md`) but never measured against a
  threshold the experiment committed to before it ran.
- **The evaluation cohort is taken as given.** Nothing compares the cohort a
  model is evaluated on to the cohort it will meet — the reference
  (train-era or prior-period) distribution — so covariate shift / OOD is
  invisible. A model lifted onto a shifted cohort reports a clean, corrected,
  per-slice `improved` and no stage in the loop can see that the ground moved.

The failure this invites: a candidate improves the aggregate and every large
slice, the one small slice that collapsed is within sampling noise and is
dismissed *because it has no interval*, and the evaluation cohort turns out
to be materially shifted from the deployment cohort the claim is made about.
Every individual stage is honest; the composition reports a robust result
about a distribution nobody checked.

### What expert practice requires

Surveyed practice (robustness auditing, subgroup/fairness analysis,
distribution-shift monitoring) converges on four rules.

1. **Put uncertainty on every group, not just the aggregate.** A subgroup
   delta is a statistic over a sample; it needs an interval (bootstrap over
   the held-out samples), and a claim it "regressed" needs that interval to
   exclude the tolerance.
2. **State the worst group and the floor.** The headline is not "ok"; it is
   the worst-performing group's lower bound judged against a floor the
   experiment pre-registered.
3. **Check the cohort you evaluated on.** Covariate distribution is compared
   against a reference cohort before the result is trusted; detectable shift
   is a first-class finding, not a footnote.
4. **Pre-register the robustness plan.** The floors, the reference cohort,
   and the shift features/threshold are declared in `EXP.md` *before* the
   run, so a floor is committed rather than chosen after seeing the result.

## Decision

Introduce a first-class **robustness contract**: a new ML-owned contract
`SELF/blocks/robustness-contract.md` that makes the rules normative; an
extension of `skills/evaluate.py` to compute **bootstrap per-group
intervals**, a **`worst_group` guarantee**, and a **`shift` block** (PSI
against a reference cohort); a new gate `G8`; a `## Robustness` section in
`EXP.md`; and an oracle that refuses DECIDE→advance on an experiment that
declared a robustness plan but did not record its verdict. Stdlib only,
deterministic, no network — the same shape as the rest of the harness.

### 1. Bootstrap per-group intervals

`evaluate.py --slices <col>` already reads a run's predictions artifact
(`kind: predictions`) into per-sample records and groups them by slice
value. Extend the group computation:

- For each common group value, resample the per-sample metric values
  (`--bootstrap N`, default 1000; **deterministic seed** derived from the
  experiment/group so a re-run reproduces the interval) and report a
  percentile confidence interval on the **delta** (candidate − baseline).
- A group is `regressed` only when the CI's **upper** bound sits below
  −`tolerance`; `improved` when the **lower** bound exceeds `+tolerance`;
  otherwise `within-tolerance`. The bare-mean verdict is replaced.
- With fewer than `--bootstrap-min-samples` per side (default 20) the group
  is reported `undetermined` with `ci: null` — a small group is not silently
  called either way (the same rule ADR 0002 applied to a single-seed
  comparison).

Bootstrap is used here and nowhere else, exactly as ADR 0002 reserved it:
the sample is the held-out set (many rows), not the seed count (few), so
resampling is honest.

### 2. A first-class worst-group guarantee

Add a `worst_group` object to the `robustness` block — the honest headline:

```jsonc
"robustness": {
  "worst_group": {
    "field": "group", "value": "A", "metric": "accuracy",
    "delta": -0.06, "ci": [-0.11, -0.01], "n": 42,
    "floor": -0.02,          // from EXP.md ## Robustness, null if unstated
    "verdict": "below-floor" // ok | below-floor | undetermined | not_applicable
  },
  "max_slice_gap": 0.09, "tolerance": 0.02,
  "regressed_slices": ["A"], "verdict": "below-floor"
}
```

- **Worst group** is the group with the lowest CI lower bound on the
  direction-of-interest metric (wrong-direction groups first), computed over
  single slices *and* their declared **intersections** (`--slices a,b`).
- **Floor** comes from `EXP.md` `## Robustness`; with a floor stated,
  `verdict` is `below-floor` when the lowering bound is under it. With no
  floor the group is reported with its interval and `verdict: ok`
  (recorded, but not gated) — the gap is visible.
- `robustness.verdict` becomes `ok | below-floor | undetermined |
  not_applicable`, replacing the ad-hoc `slice-regression`.

### 3. Distribution-shift detection (stdlib PSI)

A model may register a **cohort artifact** — `kind: cohort`,
`artifacts/cohorts/<cohort-id>/cohort.json`, one record per sample:
`{"key": "...", "features": {"<col>": <value>}, "cohort": "reference"}`.
`evaluate.py --shift-reference <cohort-id> --shift-features <col[,col]>`
compares the reference cohort's feature distribution against the **evaluation
cohort** (the same feature columns, taken from the evaluated run's cohort or
predictions artifact):

- **Continuous feature** — bin on the reference's deciles; PSI =
  `Σ (aᵢ − bᵢ)·ln(aᵢ / bᵢ)` over the bin proportions (Laplace-smoothed), the
  standard population-stability index.
- **Categorical feature** — PSI over category frequency deltas.
- Per feature, record `{psi, bins/categories, verdict}`; a feature is
  `shifted` when `psi > --shift-threshold` (default 0.25). The block's
  `verdict` is `shifted | stable | not_applicable:<reason>` — the reference
  cohort, being a reference run/cohort, is named and its dataset signature
  must match (`compare.py`).

Absent a cohort artifact or a declared reference — `shift` is
`{"not_applicable": "<reason>"}` and `EVALUATION.md` says so explicitly.
Absence is a recorded fact, never a silent gap.

### 4. Pre-registration in `EXP.md`

`EXP.md` gains a `## Robustness` section:

```markdown
## Robustness
- Floor: accuracy >= 0.85 on test (aggregate pass)
- Worst-group floor: -0.02 delta on test  (the commitment)
- Shift features: region, tenure
- Shift reference: cohort-train-2026-11
- Shift threshold: 0.25
```

`evaluate.py` reads it: the `worst_group.floor` and the shift features/
threshold default from it, so the commitment is authored before the run.
A result that clears the aggregate but falls below the worst-group floor is
not a pass — the floor was committed, and it is now measured.

### 5. Oracle, gate, and wiring

- `robustness_ready(expd)` mirrors `evaluation_ready` / `selection_ready`:
  when `EXP.md` declares a `## Robustness` section, `evaluation.json` must
  carry a non-stub `worst_group` (with a `verdict`) and a `shift` block
  (`shifted | stable | not_applicable:<reason>`). Absent a declared plan,
  the guard is a no-op.
- `oracle.py decide --outcome=advance` and `oracle.py finish
  --outcome=advance` require it, alongside `evaluation.json` and
  `selection.json`. `iterate`, `escalate`, and `stop` are unaffected.
- A new gate **`G8 — Robustness & shift recorded`** (Before: decide;
  Check: `file:experiments/<name>/evaluation.json`) gives operators a hook.
- **`evaluate.py --check`** validates the new sections in `EVALUATION.md`
  (a worst-group line and a shift line, or `not applicable`).
- **`experiment-analyst`** never reports the aggregate as "robust" without
  the `worst_group` interval; **`auditor`** gains a "Robustness check"
  (floors reconciled with the run, reference-cohort signature matched,
  shift surfaced, small groups not silently called).

### 6. `compare.py` stays the quick tool

`compare.py` remains the interactive diff and does not gain bootstrap,
worst-group, or shift logic; `evaluate.py` owns the recorded artifact, as it
already does for intervals and Holm. Keeping the quick loop quick and the
contract strict is the same split ADR 0002 drew between the two skills.

## Alternatives considered

- **Keep bare-mean slice verdicts; just add a floor.** Rejected: a floor on
  a noisy small-group mean is not a guarantee — the same group passes or
  fails on seed luck. The interval is what makes the floor meaningful.
- **Bootstrap every metric (aggregate included).** Rejected for the same
  reason ADR 0002 kept the aggregate t-based: with 2–5 seeds the sample is
  the seed count, and resampling it invents precision. Bootstrap belongs on
  the held-out rows (slices/groups), not the seed groups.
- **Use a train/test shift test that needs the raw training set.** Rejected:
  the harness does not own the training data pipeline, and requiring the full
  train set would make shift detection unusable. A declared, hashed
  **reference cohort** is enough to detect drift and keeps the artifact
  small and registerable.
- **JS divergence instead of PSI.** Kept as a possible later refinement, not
  the headline: PSI is the monitoring-standard, symmetric, closed-form, and
  directly interpretable against the 0.1 / 0.25 rule of thumb. One simple,
  stated statistic beats two unstated ones.
- **Make cohorts mandatory.** Rejected: it imposes a data-export shape the
  harness does not own. Optional-but-explicit makes the gap visible without a
  rewrite, exactly as the predictions artifact does.
- **Fold robustness into `evaluation-contract.md`.** Rejected: the contract
  is already large and about a single judgment; robustness is a distinct
  obligation (who is hurt, and on what distribution) with its own floors,
  artifacts, and gate. A separate contract keeps each one small and citable.
- **Ship shift detection first, floors later.** Rejected: a shift flag with
  no worst-group guarantee still lets an aggregate pass hide a subgroup
  collapse; the guarantee is what the floors are for. Order the phases so the
  measured commitment lands first.

## Consequences

- `openharness-ml` gains one contract (`robustness-contract.md`), one
  artifact kind (`cohort`), one gate (`G8`), an `EXP.md` section
  (`## Robustness`), two `evaluation.json` fields (`robustness.worst_group`,
  `shift`), and a tightened oracle DECIDE/finish guard.
- A result can no longer be called robust on a small-group bare mean: the
  worst group travels with an interval and a pre-registered floor, and the
  cohort it was measured on is compared to a stated reference.
- Experiments that declare a robustness plan will need a cohort artifact and a
  floor they did not need before — the intended cost, and the point. An
  experiment with no `## Robustness` section is unchanged.
- Bootstrap and PSI are a few dozen stdlib lines; cost is bounded:
  deterministic, no network, no new runtime module. `evaluate.py` and the
  oracle guard are the bulk of it.
- Some previously-`ok` slices will report `undetermined` once the sample-size
  guard is applied — the intended cost of not calling a six-sample swing.

## Phases

1. **P4.1 — bootstrap per-group intervals + worst-group guarantee.**
   `robustness-contract.md`, the `## Robustness` section in `EXP.md`,
   `evaluate.py --bootstrap` group CIs, the `worst_group` block with floors
   read from `EXP.md`, and the `robustness.verdict` vocabulary. Tests:
   bootstrap CI on a synthetic multi-sample slice; a subgroup below its floor
   flagged `below-floor`; a small group `undetermined`; floor unstated →
   recorded but not gated.
2. **P4.2 — cohort artifact + shift detection.** The `kind: cohort`
   artifact, `evaluate.py --shift-reference` / `--shift-features` computing
   PSI per feature, the `shift` block, and `not_applicable` + reason when
   absent. Tests: a shifted cohort flagged `shifted`; identical cohorts
   PSI ≈ 0 / `stable`; absent reference → `not_applicable`.
3. **P4.3 — pre-registration, gate, and wiring.** Oracle `robustness_ready`
   guard for a declared plan; gate `G8`; `evaluate.py --check` validates the
   new sections; `commands/eval.md`, `experiment-analyst`, and `auditor`
   consume `worst_group` / `shift`. Tests: advance refused without a
   recorded worst-group/shift when the plan is declared; `--check` flags a
   missing robustness line; `G8` blocks DECIDE.

Each phase lands on a `chore/*` branch as its own PR per the loop-state/PR
convention; the contract `SELF/blocks/robustness-contract.md` and the
`EXP.md`/`GATES.md` template edits land with P4.1.
