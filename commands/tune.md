# /tune <name> — Hyperparameter sweep over an experiment

Run a grid/random/Optuna sweep where each point is a tracked run under the
same experiment.

## Arguments

`<name>` — existing experiment with a working entrypoint and EXP.md budget.

## Workflow

1. Check `oracle.py --exp <name> status`. The loop should be in CONFIGURE
   (or DECIDE with a prior `iterate`). If blocked, resolve first.
2. Build the sweep plan: a list of config variants. Write them as
   `experiments/<name>/tune/sweep-<n>.yaml` (a simple list of
   `param: value` overrides) or let Optuna generate them — Optuna is
   optional; a static list is fine.
3. **Budget check (mandatory).** Estimate cost per point × number of points.
   If it exceeds the remaining EXP.md budget, shrink the sweep or ask the
   user to raise the budget line in EXP.md. Never exceed silently.
4. For each point:
   - Write `experiments/<name>/runs/<run-id>/config.yaml` = base config +
     overrides.
   - Execute `run_experiment.py` with the same entrypoint/seeds/datasets.
   - `track.py register --exp <name> --run-dir <run-dir>`.
   - `oracle.py record --run=<run-id> --cost='{"gpu-hours": X}'`.
5. After the sweep: `compare.py --exp <name> --baseline <base-run>` to rank
   points; feed the best config back via `oracle.py decide`.

## Rules

- Every sweep point is a full evidence run — no shortcuts, no shared
  provenance.
- Sweep on train/val only; the test split stays untouched until `/eval`.
- Optuna may be used for suggestion only; the harness records, Optuna
  proposes. Deterministic seeds required per point.
