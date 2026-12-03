# /finetune <name> — Pretrained-model adaptation experiment

Fine-tune a pretrained model (LoRA/PEFT, full fine-tune, or adapter) as a
first-class experiment with the same EXP/GATES/LOOP/run structure.

## Arguments

`<name>` — new or existing experiment.

## Workflow

1. If new: scaffold via `/experiment <name>` conventions, then specialize:
   - EXP.md: approach = `finetune`, base model + revision pinned
     (e.g. `org/model@<sha-or-tag>`), PEFT method (LoRA rank/alpha/target
     modules or "full"), catastrophic-forgetting eval metric added to
     success criteria.
   - GATES.md additions:
     - `G-base-model` (Before: configure): base model license/terms
       reviewed — file or manual check.
     - `G-catastrophic` (Before: evaluate): a forgetting probe metric is
       defined in success criteria.
2. Data: `/data` contract must cover the fine-tuning corpus AND the eval
   benchmark separately — they must not overlap (data_audit leakage check).
3. Configure: `config.yaml` records base model id+revision, PEFT config,
   lr schedule, epochs, eval cadence.
4. Train via `run_experiment.py` like any run; adapter/checkpoint artifacts
   go to `artifacts/checkpoints/<run-id>/` and are manifest-referenced.
5. Evaluate via `/eval`; include the forgetting probe alongside task
   metrics in EVALUATION.md.

## Rules

- Pin the base model by revision/hash — "latest" is not reproducible.
- PEFT vs full fine-tune is a DECIDE-level design choice; record rationale
  in EXP.md or challenge it via `/challenge-decision`.
- Never fine-tune on the benchmark test split.
