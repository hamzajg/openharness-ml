# EVALUATION — <<experiment-name>>

> Produced by `/eval`. Cites `evaluation.json` (schema
> `openharness.evaluation/1`); introduces no number that is absent from it.
> Every claim carries a run-id and states its split. Fill every `<<...>>`.
> See `SELF/blocks/evaluation-contract.md`.

Source record: `evaluation.json` (generated <<UTC timestamp>>)
Held-out split judged: <<test>>
Baseline run(s): <<run-id[,run-id…]>> · Candidate run(s): <<run-id[,run-id…]>>

## Comparison

*Values from `evaluation.json.comparisons`. Every row cites run-ids.*

| Metric | Split | Baseline (CI) | Candidate (CI) | Δ | Run-ids |
|---|---|---|---|---|---|
| <<accuracy>> | <<test>> | <<0.80 (0.78–0.82)>> | <<0.85 (0.83–0.87)>> | <<+0.05>> | <<base:… → cand:…>> |

## Significance

*Corrected p-value, effect size (Cohen's d), and n per side. A single run
per side is `UNDETERMINED` — say why.*

| Metric | n (base/cand) | Effect size | p (corrected) | Significant |
|---|---|---|---|---|
| <<accuracy>> | <<3/3>> | <<1.2>> | <<0.03>> | <<yes>> |

## Criteria

*One row per `EXP.md` success criterion.*

| Metric | Comparator | Threshold | Split | Observed | Verdict |
|---|---|---|---|---|---|
| <<accuracy>> | <<≥>> | <<0.85>> | <<test>> | <<0.85>> | <<met>> |

Non-inferiority constraints: <<each with verdict, or "none">>

## Per-slice

*Per-slice metrics and the non-inferiority check, or `not applicable —
<reason>` (e.g. no predictions artifact).*

- <<slice value>>: <<metric value — vs baseline delta — verdict>>

Worst slice: <<name>> · max slice gap vs baseline: <<value>>

## Robustness

*The worst-group guarantee and the shift check from `evaluation.json`
(`robustness.worst_group`, `shift`), or `not applicable — <reason>`.
Required when EXP.md declares a `## Robustness` plan (robustness-contract.md).*

- Worst group: <<field=value — delta (CI) — floor — verdict (ok | below-floor | undetermined)>>
- Shift: <<verdict (shifted | stable) per feature, or not applicable — <reason>>

## Reproducibility

*The reproduction verdict from `reproduction.json`, or `not applicable —
<reason>`. Required when EXP.md declares a `## Reproducibility` plan with
`Reproduce: yes` (reproducibility-contract.md).*

- Reproduction: <<verdict (reproduced | deviated | incomparable) — repro run-id → original run-id — tolerance>>

## Calibration

*ECE / Brier / reliability bins for probabilistic models, or `not
applicable — <reason>`.*

- ECE: <<value>> · Brier: <<value>>

## Error analysis

*Confusion/error structure, or `not applicable — <reason>`.*

- <<top confused pair: count>>

## Verdict

<<One paragraph: does the candidate meet the EXP.md criteria, and what is
the recommended DECIDE outcome (`advance | iterate | escalate | stop`)?
Ground it in the sections above; name the run-ids the recommendation rests
on.>>
