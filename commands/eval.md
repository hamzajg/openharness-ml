# /eval <name> — Evaluate an experiment against its named baseline

Produce the checked record `evaluation.json`, write `EVALUATION.md` citing
it, and flag regressions.

## Arguments

`<name>` — experiment with at least one COMPLETE run.

## Workflow

1. `oracle.py --exp <name> status` — confirm state is EVALUATE or later.
   If still in TRAIN/CONFIGURE, finish runs first.
2. Identify candidate run(s) and the named baseline (from EXP.md success
   criteria; baseline must itself be a verified run — see G3).
3. If evaluation hasn't run yet, execute the eval entrypoint via
   `run_experiment.py` (eval-only config is fine — it is still a run with
   provenance).
4. Produce the checked record `experiments/<name>/evaluation.json`:
   ```
   python skills/evaluate.py --exp <name> --baseline <run-id[,ids]> \
     --candidate <run-id[,ids]> [--metric <key>] [--slices <field>] \
     [--shift-reference <cohort-id>] [--shift-features <col[,col]>]
   ```
   Multi-seed groups: pass comma-separated run-ids per side (t-based CIs,
   Cohen's d, and the Holm-corrected Welch test are computed). `--slices`
   names a predictions-artifact column (`kind: predictions`); calibration
   and error analysis are included when the artifact carries probabilities
   / `y_true`+`y_pred`. `--shift-reference` / `--shift-features`
   (or the `## Robustness` plan in EXP.md) compare the evaluated cohort to
   a reference cohort by PSI. Absent an artifact or reference, those
   sections are recorded `not_applicable` with a reason. Use `compare.py`
   for a quick table during CONFIGURE/TRAIN; `evaluate.py` produces the
   recorded artifact.
5. Write `experiments/<name>/EVALUATION.md` from
   `SELF/blocks/templates/EVALUATION.md`, citing `evaluation.json`:
   - metric table: baseline value, candidate value(s), delta, CI, run-ids
   - per-criterion verdict vs EXP.md thresholds (met / not met / regressed)
   - significance note (n per side, corrected p, effect size; UNDETERMINED
     if single-run)
   - per-slice / calibration / error-analysis sections, or `not applicable —
     <reason>`
   - when EXP.md declares a `## Robustness` plan: a worst-group line
     (`robustness.worst_group`) and a shift line (`shift`), or
     `not applicable — <reason>`
   - when EXP.md declares a `Reproduce: yes` plan: the reproduction verdict
     from `runs/<repro-id>/reproduction.json` (reproduced | deviated |
     incomparable), or `not applicable — <reason>`
   - every number cites a run-id — no orphan claims
6. Validate: `python skills/evaluate.py --check --exp <name>` — exits 1 on a
   missing section, an uncited metric/run-id, a missing EXP.md criterion, or
   (when a robustness plan is declared) a missing worst-group / shift line,
   (when a reproduction plan is declared) a missing reproduction line.
   Fix EVALUATION.md until it passes. Reconcile the compute ledger:
   `python skills/budget.py --exp <name>` writes `budget.json`, and
   `python skills/budget.py --exp <name> --check` exits 7 when spend is over
   cap without a recorded `Waiver:`, or the record is stale.
7. `oracle.py record` any eval-only runs, then `oracle.py next` → DECIDE.

## Rules

- Test-split metrics only in EVALUATION.md; val metrics belong in run logs.
- EVALUATE→RECORD requires a valid, non-stub `evaluation.json`
  (`oracle.py`); gate `G6` blocks RECORD on its presence.
- A slice regression beyond tolerance (`robustness.regressed_slices`) fails
  the evaluation even if the aggregate metric improved.
- A declared `## Robustness` plan must be recorded: DECIDE→advance requires
  a `worst_group` verdict and a `shift` block — or an explicit
  `not_applicable` reason; gate `G8` blocks DECIDE on it
  (`robustness-contract.md`).
- A worst group below its pre-registered floor (`worst_group.verdict:
  below-floor`) or a materially shifted cohort (`shift.verdict: shifted`) is
  a CONCERNS/BLOCK, not a clean pass — even when the aggregate improved.
- A declared `Reproduce: yes` plan must be recorded: DECIDE→advance requires
  a `reproduction.json` with `verdict: reproduced` — or an explicit
  `not_applicable` reason; gate `G9` blocks DECIDE on it
  (`reproducibility-contract.md`). A `deviated` or `incomparable`
  reproduction invalidates the run's claims — escalate, do not advance.
- A REGRESSION flag from compare.py must appear in EVALUATION.md and feed
  the DECIDE outcome (usually `iterate`).
- Spend must reconcile with the evidence: `budget.py --check` exits 7 when a
  declared unit is at or over its cap without a recorded `Waiver:` — DECIDE→
  advance is refused and gate `G10` blocks it (`budget-contract.md`). A
  recorded waiver makes the overrun a fact, not a pass — surface it in
  EVALUATION.md.
- Regressions vs non-inferiority constraints in EXP.md count as failure
  even if the primary metric improved.
