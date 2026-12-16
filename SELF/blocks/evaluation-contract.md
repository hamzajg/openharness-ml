# Evaluation Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every claim of model performance in an `EVALUATION.md`, `MODEL-CARD.md`,
> or experiment verdict.
> Design record: `docs/adr/0002-evaluation-rigor.md`.

## Principle

> **A number without an interval, a corrected significance, and a stated
> split is not a result. A gain that hides a subgroup regression is not a
> gain.**

An experiment's success is decided by `experiments/<name>/evaluation.json` —
a machine-readable, re-derivable record — not by the prose of
`EVALUATION.md`. The prose cites the record; nothing rests on a number that
is absent from it.

## Two artifacts

- **`evaluation.json`** (schema `openharness.evaluation/1`) — the *checked*
  artifact. Every point estimate, interval, p-value, slice, and verdict the
  evaluation rests on lives here. Written by `skills/evaluate.py`.
- **`EVALUATION.md`** — the human narrative. It cites `evaluation.json` and
  contains the required sections below; it introduces no number that is not
  in the JSON.

## `evaluation.json` (schema `openharness.evaluation/1`)

```jsonc
{
  "schema": "openharness.evaluation/1",
  "experiment": "name",
  "generated": "<UTC timestamp>",
  "split": "test",                              // the held-out split judged
  "dataset": {"content_sha256": "…", "split_sha256": "…"},  // or null
  "baseline": ["<run-id>", …],                  // ≥1
  "candidates": ["<run-id>", …],                // ≥1
  "correction": "holm",                         // multiple-comparison method
  "alpha": 0.05,
  "comparisons": [
    {
      "metric": "accuracy",
      "split": "test",
      "baseline":  {"mean": 0.80, "ci": [0.78, 0.82], "n": 3},
      "candidate": {"mean": 0.85, "ci": [0.83, 0.87], "n": 3},
      "delta": 0.05,
      "effect_size": 1.2,                        // Cohen's d
      "p_value": 0.01,
      "p_adjusted": 0.03,                        // after correction
      "significant": true,
      "verdict": "improved"                      // improved|regressed|within-noise|incomparable|undetermined
    }
  ],
  "criteria": [                                  // vs EXP.md success criteria
    {"metric": "accuracy", "comparator": ">=", "threshold": 0.85,
     "split": "test", "observed": 0.85, "verdict": "met"}
  ],
  "slices": [                                    // or {"not_applicable": "<reason>"}
    {"field": "group", "value": "A", "metric": "accuracy",
     "baseline": {"mean": 0.90, "n": 40}, "candidate": {"mean": 0.70, "n": 40},
     "delta": -0.20, "ci": [-0.31, -0.09], "verdict": "regressed"}
  ],
  "robustness": {                                // or {"not_applicable": "…"}
    "worst_group": {"field": "group", "value": "A", "metric": "accuracy",
                    "delta": -0.20, "ci": [-0.31, -0.09], "n": 40,
                    "floor": -0.02, "verdict": "below-floor"},
    "max_slice_gap": 0.20, "tolerance": 0.0, "regressed_slices": ["A"],
    "verdict": "below-floor"},   // ok|below-floor|undetermined|not_applicable
  "shift": {                                     // or {"not_applicable": "…"}
    "reference": "cohort-train-2026-11", "threshold": 0.25,
    "features": [{"name": "region", "kind": "categorical", "psi": 0.41,
                  "verdict": "shifted"}],
    "verdict": "shifted"},                       // shifted | stable
  "calibration": {"ece": 0.04, "brier": 0.11, "n": 200,
                  "bins": [{"bin": [0.0, 0.1], "count": 20,
                            "confidence": 0.05, "accuracy": 0.1}]},
                                                 // or {"not_applicable": "…"}
  "error_analysis": {                            // or {"not_applicable": "…"}
    "n": 200, "classes": ["0", "1"], "total_errors": 12,
    "per_class": [{"label": "0", "support": 100, "errors": 5, "error_rate": 0.05}],
    "top_confusions": [{"true": "1", "pred": "0", "count": 7}]
  }
}
```

`comparisons`, `criteria`, `slices`, `robustness`, `shift`, `calibration`,
and `error_analysis` may each be replaced by `{"not_applicable": "<reason>"}`
when the input needed to compute them is genuinely absent (e.g. no
predictions artifact → no slices/calibration). The reason is a required
string: absence is a recorded fact, never a silent gap.

## Verdict vocabulary

- **Per comparison** — `improved` · `regressed` · `within-noise` ·
  `incomparable` · `undetermined`.
  - `improved` requires a favourable effect **and** significance surviving
    correction; a favourable delta that does not clear noise is
    `within-noise`; one run per side (no interval) is `undetermined`;
    a differing dataset/split hash is `incomparable`.
- **Per criterion** — `met` · `not-met` · `regressed` · `undetermined`,
  judged against the metric/comparator/threshold/split named in `EXP.md`.

## Required sections of `EVALUATION.md`

Each section states its split; every numeric claim cites a run-id.

1. `## Comparison` — metric table: baseline value, candidate value(s), delta,
   confidence interval, run-ids.
2. `## Significance` — corrected p-value, effect size, n per side; or an
   explicit `UNDETERMINED` with the reason (e.g. single run).
3. `## Criteria` — each `EXP.md` success criterion with its verdict.
4. `## Per-slice` — per-slice results and the non-inferiority check, or
   `not applicable — <reason>`.
5. `## Calibration` — ECE / Brier / reliability, or `not applicable —
   <reason>`.
6. `## Error analysis` — confusion/error structure, or `not applicable —
   <reason>`.
7. `## Verdict` — the recommendation to DECIDE, grounded in the above.

## Rules

### 1. Uncertainty is mandatory

Every headline metric carries a confidence interval. One run per side has
no interval and is reported `undetermined`, not as a bare number.

### 2. Significance is corrected

A p-value is reported alongside the effect size and corrected for the
number of comparisons made (`correction` + `p_adjusted`). An uncorrected p
is never the basis of an `improved` verdict.

### 3. Evaluate per-slice

When slices are declared, each metric is reported per slice; a slice
regression beyond tolerance fails the evaluation even if the aggregate
improved (`commands/eval.md` non-inferiority rule). `evaluate.py` records
the per-slice deltas and flags them in `robustness.regressed_slices`
(`--slice-tolerance`, default 0).

### 4. Calibrate probabilistic models

When the model emits probabilities, report ECE / Brier / reliability.
Accuracy alone does not satisfy the contract for a probabilistic model.

### 5. Held-out discipline is recorded

`evaluation.json.split` names the held-out split; a number sourced from a
train/val split is not a test number. The oracle's EVALUATE→RECORD
transition requires a valid, non-stub `evaluation.json`, and
`oracle.py finish --outcome=advance` requires one too.
`evaluate.py --check` validates `EVALUATION.md` against this contract
(required sections, every metric/run-id cited, every EXP.md criterion
present); it exits 1 on a violation so it can gate the loop.

### 6. Predictions artifact is optional but explicit

Slices, calibration, and error analysis require a per-sample predictions
artifact (`kind: predictions` in a run's `manifest.json`, stored under
`artifacts/predictions/<run-id>/`; `artifact-contract.md`). One record per
held-out sample: `{key, y_true, y_pred, prob…}` plus any slice column
(e.g. `group`). When absent, those sections are `not_applicable` with a
reason and `EVALUATION.md` says so explicitly. `evaluate.py` derives a
per-sample metric value from `metrics{}` > a metric-named field > the
`y_true`/`y_pred` pair (accuracy/correctness), and binary ECE/Brier from
`prob` or `probs[1]` with `y_true ∈ {0,1}`.

## Violations

| Violation | Consequence |
|---|---|
| `evaluation.json` missing / stub / wrong schema | EVALUATE cannot advance to RECORD |
| A headline metric with no interval (n≥2 present) | CONCERNS in audit |
| `improved` verdict on an uncorrected or non-significant delta | CONCERNS/BLOCK; verdict demoted to `within-noise` |
| Slice regression beyond tolerance hidden in the aggregate | BLOCK |
| Number in `EVALUATION.md` absent from `evaluation.json` | CONCERNS in audit |
| Reported split is not the held-out split | BLOCK |

## Rationale

The failure this contract prevents: an `EVALUATION.md` declares success on
a seed-noise delta, an uncorrected p among many metrics, and an aggregate
that a single slice contradicts — and no stage in the loop can catch it.
Persisting the numbers in a checked artifact makes the claim re-derivable;
intervals, correction, slices, calibration, and error structure make the
claim honest.

## How it interlocks

- **evidence-bundle.md** — a run is the evidence bundle; this contract
  turns runs into a *judged* evaluation (`evaluation.json`).
- **data-contract.md** — `dataset_signature` (content + split hash) decides
  comparability; a differing signature is `incomparable`, not compared.
- **reproducibility-contract.md** — an `evaluation.json` may cite only
  VERIFIED runs; a claim resting on an UNVERIFIED run is unsupported.
- **audit-verdicts.md** — the `auditor` re-verifies the JSON against the
  runs and disposes PASS / CONCERNS / BLOCK.
- **gates.md** — carries `G6 — Evaluation protocol satisfied`, satisfied by
  `file:experiments/<name>/evaluation.json`.

## Implementation status

- **P2.1** — contract + checked artifact (`evaluation-contract.md`,
  `EVALUATION.md` template, oracle `evaluation.json` requirement, gate
  `G6`). Shipped.
- **P2.2** — uncertainty & significance (`evaluate.py` CI, Cohen's d, Welch
  test with Holm–Bonferroni correction). Shipped.
- **P2.3** — slices, robustness, calibration (`evaluate.py --slices`
  per-slice deltas, `robustness` worst slice + max gap + `regressed_slices`
  flag, binary ECE/Brier/reliability when a predictions artifact carries
  probabilities, `not_applicable` + reason otherwise). Shipped.
- **P2.4** — error analysis + wiring (`evaluate.py` confusion/error
  summary, `evaluate.py --check` validating `EVALUATION.md` against this
  contract, `/eval` + experiment-analyst + auditor consume `evaluation.json`,
  `oracle.py finish --outcome=advance` requires a valid `evaluation.json`).
  Shipped.
