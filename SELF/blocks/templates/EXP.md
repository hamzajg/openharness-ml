# EXP — <<experiment-name>>

> Fill every `<<...>>`. No `<<...>>` may remain when the experiment leaves
> FRAME. Inline instructions in *italics*.

## Hypothesis

<<One paragraph: what you believe will improve, why, and what would falsify
it. E.g. "LoRA fine-tuning of <<base-model>> on <<dataset>> will beat the
<<baseline>> zero-shot baseline on <<metric>> because ...">>

## Model / config choice

- Approach: <<e.g. LoRA fine-tune | full fine-tune | train-from-scratch>>
- Base model / architecture: <<...>>
- Framework: <<pytorch | tensorflow | jax | sklearn | other>>
- Entrypoint: <<command that trains/evaluates, e.g. `python src/train.py --config {config}` >>

## Dataset

- Dataset name + version: <<...>>
- Data-contract hash: <<sha256 from /data — required before GATES pass>>
- Splits: <<train/val/test sizes and stratification>>
- Known issues: <<label noise, imbalance, drift — or "none known">>

## Success criteria

*Each criterion: metric, comparator, threshold. Compared against a NAMED
baseline — never against an unrecorded number.*

| Metric | Baseline | Threshold | Split |
|---|---|---|---|
| <<e.g. accuracy>> | <<baseline name + its recorded value/run-id>> | <<e.g. ≥ 0.85>> | <<test>> |
| <<e.g. f1_macro>> | <<...>> | <<...>> | <<test>> |

- Non-inferiority constraints: <<metrics that must NOT regress, e.g.
  latency ≤ baseline, fairness gap ≤ 0.02 — or "none">>
- `nondeterminism_tolerance`: <<default: exact; justify any nonzero value>>

## Search plan

*Pre-registration (selection-contract.md). Declare the search BEFORE running:
a candidate chosen as the best of K is corrected for K and must be confirmed
on fresh data. "none" = a single pre-registered run, no search.*

- Planned trials: <<e.g. 20 — the number of configs to be scored; "none" for a single run>>
- Search space: <<which hyperparameters and ranges, e.g. lr ∈ {1e-4,3e-4,1e-3} × epochs ∈ {2,3,5}>>
- Selection metric: <<the metric trials are ranked by, e.g. val f1_macro>>
- Select split: <<val — where trials are scored; never test>>
- Report split: <<test — the held-out split the claim is made on>>

## Robustness

*Pre-registration (robustness-contract.md). Declare the robustness plan
BEFORE running: a worst-group floor is committed, not chosen after seeing the
result. "none" = no robustness claim is made; the loop records the gap.*

- Worst-group floor: <<e.g. -0.02 delta on test — the worst group's interval
  lower bound must clear this; "none" to record without gating>>
- Shift features: <<covariate columns to monitor for drift, e.g. region, tenure; "none">>
- Shift reference: <<cohort-id of the reference distribution, e.g.
  cohort-train-2026-11; "none">>
- Shift threshold: <<PSI above which a feature is flagged, e.g. 0.25>>

## Reproducibility

*Pre-registration (reproducibility-contract.md). Declare the reproduction
BEFORE running: a re-run that deviates beyond the committed tolerance
invalidates the run's claims. "no" = no reproduction is required; the loop
records the gap.*

- Reproduce: <<yes | no — "yes" requires a reproduction run before DECIDE advances>>
- Reproduction tolerance: <<per-metric |Δ| tolerance; 0.0 = exact (default)>>
- Reproduction of: <<the run the claim rests on — a run-id, or "candidate">>

## Compute budget

*Required. The oracle hard-stops TRAIN when this is exhausted. Be honest —
underestimating wastes a blocked loop, overestimating invites waste.*

- Budget: <<e.g. 8 gpu-hours | 20 runs | both>>
- Waiver: <<reason — the only way an overrun may stand; leave blank otherwise>>
- Used so far: <<oracle tracks this — do not hand-edit>>
- Estimated cost per run: <<...>>

## Privacy / ethics

- Data sensitivity: <<public | internal | pii | other>>
- Review required: <<yes/no — if yes, gate G-ethics stays pending until a
  human signs off>>
- Known risks: <<bias, dual-use, license issues — or "none identified">>

## Keep / retention

- Artifacts to protect: <<checkpoint of final model | none — default
  retention applies>>
