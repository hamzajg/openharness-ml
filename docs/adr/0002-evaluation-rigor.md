# ADR 0002 — Evaluation rigor

Status: proposed · 2026-12-15 · relates to
`SELF/blocks/evaluation-contract.md`, `SELF/blocks/reproducibility-contract.md`,
`SELF/blocks/data-contract.md`, `SELF/blocks/evidence-bundle.md`,
`commands/eval.md`, `agents/experiment-analyst.md`, `agents/auditor.md`,
`skills/evaluate.py`, `skills/compare.py`, `skills/oracle.py`

## Context

Two of the three things an experiment can be wrong about are now
machine-checked. `reproducibility-contract.md` makes the *model* path
checkable — a run without complete provenance is UNVERIFIED and cannot
support a claim. `data-contract.md` (ADR 0001) makes the *data* path
checkable — a dataset is a frozen, hashed, leak-checked artifact with a
recorded partition, and two runs on different splits are INCOMPARABLE.

The third path — turning runs into a defensible *claim* — is the weakest
link. `EVALUATION.md` is free prose; `compare.py` reports a point delta
and nothing else rigorous:

- **`EVALUATION.md` is not a structured artifact.** The oracle's
  EVALUATE→RECORD transition (`skills/oracle.py`) checks only that every
  completed run-id is cited somewhere in the file's text. Nothing checks
  that a significance statement, a confidence interval, a per-slice
  breakdown, or a calibration check exists. The success-criteria table in
  `EXP.md` (metric / comparator / threshold / split) is authored but never
  mechanically compared to the result.
- **`compare.py` reports a mean and a delta, not an interval.** A "+2.1%"
  with n=3 carries an unstated ±; the reader cannot tell a real gain from
  seed noise. There is no confidence interval, no effect size, and no
  notion of "within noise" — a delta is printed, never judged.
- **Significance is uncorrected.** `welch_ttest` returns a p-value via a
  normal approximation, compared one metric at a time. A sweep reading
  twenty metrics will produce false "improvements" at the expected rate;
  nothing corrects for multiplicity.
- **Aggregate only.** A headline gain that hides a regression on one class
  or one slice is the most common way a "successful" model ships a
  real-world failure. There is no per-slice evaluation and no
  non-inferiority check across slices.
- **No calibration, no error analysis.** For probabilistic models,
  accuracy alone hides overconfidence: an ECE/Brier/reliability view is
  absent. Confusion structure — *how* the model is wrong — is not part of
  the recorded result.
- **Held-out discipline is stated, not enforced.** `/eval` says "test-split
  metrics only in EVALUATION.md," but no artifact records which split a
  reported number came from, so a val metric mislabeled as test cannot be
  caught.

The failure this invites: `EVALUATION.md` declares a success that rests on
a seed-noise delta, an uncorrected p among many metrics, and an aggregate
that a single slice contradicts — and no stage in the loop can catch it.

### What expert practice actually requires

Surveyed practice (ML evaluation, applied statistics, model reporting)
converges on five rules.

1. **Report uncertainty, not a point.** Every headline metric travels with
   a confidence interval; a single run has no interval and is reported
   UNDETERMINED, not as a number.
2. **Judge by effect size and corrected significance.** "Improved" requires
   an effect large enough to matter *and* a p-value that survives
   correction for the number of comparisons made.
3. **Evaluate per-slice.** Aggregate metrics hide subgroup regressions; a
   gain is only a gain if it is non-inferior across the declared slices.
4. **Calibrate probabilistic models.** For any model emitting
   probabilities, report ECE / Brier / reliability alongside accuracy.
5. **Error analysis is part of the result.** The confusion structure is
   recorded, not left to a figure nobody re-derives.

## Decision

Introduce a first-class **evaluation contract**: a new skill
`skills/evaluate.py` that turns runs into a machine-readable
`evaluation.json`, a new ML-owned contract
`SELF/blocks/evaluation-contract.md` that makes the rules normative, an
`EVALUATION.md` template, and a tightened oracle transition that makes
`evaluation.json` a required, checked artifact. Stdlib only, deterministic,
no network — the same shape as the rest of the harness.

### 1. Two artifacts: a checked JSON + a narrative MD

Mirror the `metrics.json` / `manifest.json` pattern already used for runs:

- **`experiments/<name>/evaluation.json`** — the *checked* artifact, schema
  `openharness.evaluation/1`. Every number, interval, p-value, slice, and
  verdict the evaluation rests on lives here, machine-readable and
  re-derivable.
- **`EVALUATION.md`** — the human narrative. It **cites** `evaluation.json`
  and must contain the contract's required sections; it does not introduce
  numbers that are absent from the JSON.

Prose is for the reader, JSON is for the checker; conflating them makes
both worse.

### 2. `skills/evaluate.py` — the rigor engine

```
evaluate.py --exp <name> --baseline <run-id> --candidate <run-id[,run-id…]>
            [--export <track.json>] [--slices <col>] [--metric <key>] \
            [--split test] [--out experiments/<name>/evaluation.json] --repo-root .
evaluate.py --exp <name> --check        # validate EVALUATION.md vs the contract
```

It computes, per shared metric:

- **point estimate + confidence interval** — t-based CI for n≥2 runs per
  side; n=1 → `undetermined` (no interval is invented from one sample).
- **effect size** — Cohen's d between baseline and candidate groups.
- **significance** — Welch t-test p-value, then a **Holm–Bonferroni**
  correction across all metrics compared in the run.
- **verdict** — `improved | regressed | within-noise | incomparable |
  undetermined`, derived from effect, corrected significance, and
  dataset/split comparability (`compare.py` signature).

`--check` validates `EVALUATION.md` against the contract: required
sections present, every metric line carrying a run-id, and each
`EXP.md` success criterion appearing with a verdict. It exits 1 on a
violation, so it can gate the loop.

### 3. Slices, robustness, calibration

- **Per-slice metrics** — when `--slices <col>` names a column present in a
  run's **predictions artifact** (§4), `evaluate.py` reports each metric
  per slice value, plus the **worst slice** and the **max slice gap** vs
  baseline. A slice regression beyond tolerance is a failure even if the
  aggregate improved — the non-inferiority rule already stated in
  `commands/eval.md`, now computed.
- **Calibration** — when a predictions artifact carries per-sample
  probabilities, report **ECE**, **Brier**, and reliability bins. Absent
  probabilities → `calibration: null` with a reason.
- **Error analysis** — a confusion/error summary (per-class counts, top
  confused pairs) from the same artifact. Absent artifact → recorded
  `not-applicable`.

### 4. The predictions-artifact convention (optional, explicit)

The harness never owns training code, so it cannot require per-sample
output. Instead, a run *may* register a per-sample **predictions
artifact** — `kind: predictions` in `manifest.json`, stored under the
content-addressed `artifacts/` store (`artifact-contract.md`), with one
record per held-out sample: `{key, y_true, y_pred, prob…}`.

- Present → slices, calibration, and error analysis are computed.
- Absent → those sections are recorded `not-applicable` with a reason, and
  `EVALUATION.md` must say so **explicitly**. Absence is a recorded fact,
  never a silent gap.

### 5. Make `EVALUATION.md` a checked artifact

- **Oracle.** The EVALUATE→RECORD transition in `skills/oracle.py` gains a
  requirement: `evaluation.json` must exist, parse, match schema
  `openharness.evaluation/1`, and be non-stub — alongside the existing
  run-id citation check. This is the same shape as `finish` requiring a
  filled `AUDIT` verdict.
- **Gate.** A new `G6 — Evaluation protocol satisfied` (Before: record;
  Check: `file:experiments/<name>/evaluation.json`) is added to the gate
  template, giving operators a hook to block RECORD on a missing or
  malformed evaluation.
- **Auditor.** The `auditor` agent re-verifies: the JSON's numbers match the
  cited run directories, the reported split is the held-out split, and no
  "improved" verdict rests on a within-noise delta. A failure → CONCERNS/
  BLOCK per `audit-verdicts.md`.
- **Analyst + `/eval`.** `agents/experiment-analyst.md` and `commands/eval.md`
  consume `evaluation.json` instead of re-deriving deltas by hand.

### 6. `compare.py` stays the quick tool

`compare.py` remains the interactive diff (fast, table-first) for use
during CONFIGURE/TRAIN. `evaluate.py` is the rigor engine that produces the
*recorded* artifact. Keeping them separate means the quick loop stays
quick and the contract stays strict; `evaluate.py` reuses `compare.py`'s
`dataset_signature` and Welch test rather than duplicating them.

## Alternatives considered

- **Enrich `compare.py`'s printout and call it done.** Rejected: a printout
  is not checkable — the loop cannot gate on stdout, and nothing re-derives
  the claim later. The value is in a persisted, verifiable artifact.
- **Make `EVALUATION.md` itself the machine-readable source (parse the
  prose).** Rejected: parsing human prose for numbers is fragile and
  invites drift. JSON is the source; the MD cites it.
- **Pull in `scipy`/`statsmodels` for intervals and tests.** Rejected for
  the same reason the harness avoids PyYAML: t-based CI, Welch, Holm, and a
  per-slice bootstrap are a few dozen stdlib lines, and a dependency-free
  harness is the point.
- **Bootstrap every interval.** With 2–5 seeds, a t-based CI is honest and
  cheap; resampling three points produces a confident-looking interval
  that means nothing. Bootstrap is reserved for the per-slice comparison,
  where the sample is the held-out set, not the seed count.
- **Require per-sample predictions.** Rejected: it imposes a shape on user
  training code the harness does not own. Optional-but-explicit makes the
  gap visible without forcing a rewrite.
- **Correct significance by lowering the α threshold per metric.** Rejected:
  Holm is nearly as simple, is uniformly more powerful than a fixed
  Bonferroni split, and states the correction in the artifact where a
  reviewer can see it.
- **Ship evaluation rigor after the loop stabilizes.** Rejected on the same
  grounds the data pillar was first: a fast loop that reports
  uncorrected, aggregate, interval-free deltas produces confident wrong
  answers faster. Rigor is the third pillar, not a polish item.

## Consequences

- `openharness-ml` gains one skill (`evaluate.py`), one contract
  (`evaluation-contract.md`), one template (`EVALUATION.md`), one gate
  (`G6`), and a tightened oracle transition; `commands/eval.md`,
  `agents/experiment-analyst.md`, and `agents/auditor.md` are updated to
  consume the new artifact.
- Evaluation becomes a reviewable object: a reviewer can read
  `evaluation.json`, re-run `evaluate.py --check`, and know whether an
  "improved" verdict clears seed noise, holds across slices, and states
  its split.
- Multiplicity correction will demote some previously-printed
  "improvements" to `within-noise` — the intended cost. Some experiments
  will need to add a predictions artifact to obtain calibration and
  slice sections; that export is the honest price of those sections.
- Cost is bounded: stdlib-only, deterministic, no network, no new runtime
  module. `evaluate.py` and the oracle check are the bulk of it.

## Phases

1. **P2.1 — contract + checked artifact.** `evaluation-contract.md`, the
   `EVALUATION.md` template, and the `evaluation.json` schema; oracle
   requires a valid, non-stub `evaluation.json` for EVALUATE→RECORD; gate
   `G6` in the gate template. Tests: missing/stub JSON blocks RECORD;
   wrong schema blocked.
2. **P2.2 — uncertainty & significance.** `evaluate.py` computes the CI,
   Cohen's d, Welch p, and the Holm correction, and writes `comparisons`
   into `evaluation.json`. Tests: n=1 → `undetermined`; corrected p;
   `within-noise` vs `improved`.
3. **P2.3 — slices, robustness, calibration.** Per-slice metrics, worst
   slice, max slice gap vs baseline; ECE/Brier/reliability when a
   predictions artifact exists, `not-applicable` + reason otherwise. Tests:
   slice regression flagged; absent predictions → `not-applicable`; ECE
   computed from a synthetic artifact.
4. **P2.4 — error analysis + wiring.** Confusion/error summary;
   `evaluate.py --check` validates `EVALUATION.md` against the contract;
   `/eval`, `experiment-analyst`, and `auditor` consume `evaluation.json`
   and `G6`; `oracle.py finish` requires a present `evaluation.json`. Tests:
   success-criteria table checked; `--check` fails on a missing section.

Each phase lands on a `chore/*` branch as its own PR per the loop-state/PR
convention; the contract `SELF/blocks/evaluation-contract.md` and the
`EVALUATION.md` template land with P2.1.
