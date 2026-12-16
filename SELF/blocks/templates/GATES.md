# GATES — <<experiment-name>>

> Preconditions for loop transitions. Status lives in LOOP.md — only
> `oracle.py` writes it. Definitions here; never mark a gate met by editing
> LOOP.md by hand.

## G1 — Data contract frozen

- Before: configure
- Type: data
- Owner: data-engineer
- Resolver: agent
- Blocking: yes
- Check: file:artifacts/datasets/<<data-hash>>/CONTRACT.json
- Why: no run may train on unhashed, unfrozen data

## G2 — GPU/compute available

- Before: train
- Type: technical
- Owner: model-trainer
- Resolver: agent
- Blocking: yes
- Check: command:python skills/env_capture.py --probe
- Why: never burn a failed run discovering missing CUDA at hour 3

## G3 — Baseline reproducible

- Before: evaluate
- Type: technical
- Owner: experiment-analyst
- Resolver: agent
- Blocking: yes
- Check: file:baselines/<<baseline-name>>/metrics.json
- Why: claims are deltas vs a named baseline; the baseline must itself be a verified run

## G4 — Privacy/ethics review

- Before: train
- Type: decision
- Owner: human
- Resolver: human
- Blocking: <<yes if EXP.md says review required, else delete this gate>>
- Check: manual
- Why: <<from EXP.md privacy/ethics section>>

## G5 — Compute budget declared

- Before: configure
- Type: quality
- Owner: human
- Resolver: human
- Blocking: yes
- Check: section:experiments/<<experiment-name>>/EXP.md#Compute budget
- Why: the oracle refuses TRAIN without a budget line

## G6 — Evaluation protocol satisfied

- Before: record
- Type: artifact
- Owner: experiment-analyst
- Resolver: agent
- Blocking: yes
- Check: file:experiments/<<experiment-name>>/evaluation.json
- Why: RECORD requires a checked evaluation record (intervals, corrected significance, slices) — not prose alone (evaluation-contract.md)

## G7 — Selection & confirmation recorded

- Before: decide
- Type: artifact
- Owner: experiment-analyst
- Resolver: agent
- Blocking: yes
- Check: file:experiments/<<experiment-name>>/selection.json
- Why: a candidate chosen as the best of K must record K, correct for it, and be confirmed on fresh data — no best-of-K artefact (selection-contract.md)

## G8 — Robustness & shift recorded

- Before: decide
- Type: artifact
- Owner: experiment-analyst
- Resolver: agent
- Blocking: <<yes if EXP.md declares a ## Robustness plan, else delete this gate>>
- Check: file:experiments/<<experiment-name>>/evaluation.json
- Why: a declared worst-group floor and shift reference must be measured before DECIDE advances — no gain that hides a group collapse on an unchecked cohort (robustness-contract.md)

## G9 — Reproduction verified

- Before: decide
- Type: artifact
- Owner: experiment-analyst
- Resolver: agent
- Blocking: <<yes if EXP.md declares a ## Reproducibility plan with Reproduce: yes, else delete this gate>>
- Check: file:experiments/<<experiment-name>>/runs/<<run-id>>/reproduction.json
- Why: a run whose plan requires reproduction must carry a `reproduced` verdict before DECIDE advances — no claim on a run nobody re-executed (reproducibility-contract.md)

## G10 — Budget within cap

- Before: decide
- Type: quality
- Owner: experiment-analyst
- Resolver: agent
- Blocking: yes
- Check: file:experiments/<<experiment-name>>/budget.json
- Why: a claim cannot advance on an exceeded compute budget without a recorded waiver — spend is a property of the evidence (budget-contract.md)
