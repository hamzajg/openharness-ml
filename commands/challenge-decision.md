# /challenge-decision — Challenge an ML design decision

Advisory design review for experiment-level decisions. The verdict never
blocks a gate, a run, or a finish — but inside `/exp-loop` the review
*happens* before expensive compute when a decision is a one-way door.

## Arguments

All optional; one source required:

| Arg | Meaning |
|---|---|
| `--exp=<name>` | Experiment whose EXP.md `## Decisions` to review |
| `--decision="<text>"` | Inline decision when no file exists |
| `--run=<run-id>` | A run whose config/provenance reveals a design choice |
| `--focus=<lens>` | Bias: `framework` · `loss-design` · `eval-validity` · `data-ethics` |

## Lenses (ML-specific)

- **Framework choice** — PyTorch vs TF vs JAX vs sklearn: is the choice
  justified by the task, ecosystem, and team skill, or by fashion? Is the
  harness staying framework-agnostic (it must)?
- **Loss / model design** — does the loss match the metric in success
  criteria? Class imbalance handled? Label smoothing/regularization
  justified or cargo-culted?
- **Evaluation validity** — is the baseline fair (same data, same
  budget)? Is the test split truly held out? Are thresholds meaningful
  (not noise-level)? Is one run enough evidence for the claim?
- **Data ethics** — consent, PII, bias, dual-use, license of base models
  and datasets. Does the data contract cover it?

## Workflow

1. Read the decision source (EXP.md section, config.yaml, or the inline
   text) plus relevant run dirs.
2. For each applicable lens: steelman the choice, name the strongest
   alternative, state the tradeoff, and identify the cheapest experiment
   that would falsify the choice.
3. Emit a `DECISION-REVIEW.md` (in the experiment dir or as directed):
   `VERDICT: ACCEPT | REVISE | REVISIT | SPLIT` + STEELMAN /
   SMALLEST NEXT STEP / REVISIT TRIGGER.
4. Record advisory findings; never mark gates or block the loop.

## Rules

- Verdicts are advisory (D011-analog): they inform DECIDE outcomes, they
  do not enforce them.
- Review the decision, not the implementation quality — code review is
  the auditor's/wave-reviewer's job.
