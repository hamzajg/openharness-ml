# /model-card <name> — Generate MODEL-CARD.md

Produce `experiments/<name>/MODEL-CARD.md` from the runs, metrics, and
metadata — the human-readable model documentation.

## Arguments

`<name>` — experiment with recorded runs and an EVALUATION.md.

## Workflow

1. Gather inputs:
   - `EXP.md` — hypothesis, model, dataset, criteria
   - `EVALUATION.md` — final metric table
   - `oracle.py --exp <name> status` + `LOOP.state.json` — run history
   - `track.py export --exp <name>` — all runs + metrics
   - winning run's `provenance.json` + `config.yaml`
   - `AUDIT.md` verdict if present
2. Write `MODEL-CARD.md` with sections:
   - **Model details**: architecture/base model+revision, framework,
     fine-tuning method, total params if known
   - **Intended use / out-of-scope**: from EXP.md + user input
   - **Training data**: dataset name, data-contract hash, splits, known
     biases/issues
   - **Evaluation**: metric table vs baseline (cite run-ids), statistical
     caveats, audit verdict
   - **Reproducibility**: winning config summary, seeds, env pointer
     (provenance), entrypoint command, artifact manifest reference
   - **Ethical considerations & limitations**: from EXP.md privacy/ethics
   - **Versioning**: run-id(s) that produced this card; date
3. Cite run-ids for every quantitative claim — the card inherits the
   evidence-bundle contract.

## Rules

- Never invent metrics; every number traces to a run directory.
- If the audit verdict is BLOCK or absent, the card must say so — a
  model card is not a place to launder weak evidence.
- Regenerate the card when a better run supersedes the documented one;
  keep run-id citations stable.
