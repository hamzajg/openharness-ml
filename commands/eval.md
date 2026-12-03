# /eval <name> — Evaluate an experiment against its named baseline

Run the benchmark suite, compare against the baseline, write
`EVALUATION.md`, and flag regressions.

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
4. Compare:
   ```
   python skills/compare.py --exp <name> --baseline <baseline-run> \
     --candidate <run-id> [--metric <key>]
   ```
   For multi-seed evidence use `track.py export` + `--export`.
5. Write `experiments/<name>/EVALUATION.md`:
   - metric table: baseline value, candidate value(s), delta, run-ids
   - per-criterion verdict vs EXP.md thresholds (met / not met / regressed)
   - statistical note (n per side; UNDETERMINED if single-run)
   - every number cites a run-id — no orphan claims
6. `oracle.py record` any eval-only runs, then `oracle.py next` → DECIDE.

## Rules

- Test-split metrics only in EVALUATION.md; val metrics belong in run logs.
- A REGRESSION flag from compare.py must appear in EVALUATION.md and feed
  the DECIDE outcome (usually `iterate`).
- Regressions vs non-inferiority constraints in EXP.md count as failure
  even if the primary metric improved.
