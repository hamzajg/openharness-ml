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

## Compute budget

*Required. The oracle hard-stops TRAIN when this is exhausted. Be honest —
underestimating wastes a blocked loop, overestimating invites waste.*

- Budget: <<e.g. 8 gpu-hours | 20 runs | both>>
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
