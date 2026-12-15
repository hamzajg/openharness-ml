# ADR 0003 — Selection & tuning rigor

Status: proposed · 2026-12-15 · relates to
`SELF/blocks/selection-contract.md`,
`SELF/blocks/evaluation-contract.md`,
`SELF/blocks/reproducibility-contract.md`,
`SELF/blocks/templates/EXP.md`, `SELF/blocks/templates/GATES.md`,
`commands/tune.md`, `commands/exp-loop.md`,
`agents/experiment-analyst.md`, `agents/auditor.md`,
`skills/selection.py`, `skills/evaluate.py`, `skills/oracle.py`,
`skills/track.py`

## Context

ADR 0002 made a *single* evaluation honest: `evaluate.py` reports an
interval, an effect size, a Holm-corrected p across metrics, and
per-slice/calibration/error structure in a checked `evaluation.json`. It
still cannot see **the search that produced the candidate**.

The pipeline loop can look at its own results as many times as it likes:

- `/tune` runs a sweep of N configs (grid/random/Optuna) under one
  experiment and feeds the best back (`commands/tune.md`).
- `exp-loop`'s DECIDE `iterate` runs another config, and another, until a
  criterion is met — optional stopping (`commands/exp-loop.md`).
- The winning candidate is then handed to `/eval`, which compares it to the
  baseline and reports a corrected p — corrected across *metrics*, never
  across *trials*.

Three failures follow, none of them recorded anywhere in the loop:

- **Winner's curse.** The best of N noisy estimates is biased upward by
  roughly its own noise; the selected run's metric overstates the true
  value. A "+2%" that is the max of twenty configs is not the same claim as
  a pre-registered "+2%".
- **Uncounted multiplicity.** Holm corrects for the twenty *metrics* read
  once, not for the two hundred *configs* tried. The p-value of a selected
  winner is optimistic by an amount that grows with K, the number of trials
  scored on the selection split.
- **Optional stopping.** Iterating until a criterion is met inflates the
  false-positive rate; the loop records `iteration` but nothing treats each
  further look as an extra test.

The failure this invites: a sweep of twenty configs is ranked by validation
accuracy, the winner is *confirmed on the test split that the whole loop was
steered against*, and `evaluation.json` reports a clean, corrected, per-slice
`improved` — that is nonetheless a best-of-N artefact. Every individual
stage is honest; the composition is not. The evaluation contract cannot
catch this because it evaluates exactly one candidate and, by construction,
does not know how many candidates were discarded to arrive at it.

### What expert practice requires

Surveyed practice (ML methodology, sequential analysis, multiple
comparisons) converges on four rules.

1. **Pre-register the search.** The search space and the number of trials
   are declared *before* running, so "how many looks" is a committed fact
   rather than a reconstruction.
2. **Count the trials and correct for them.** A candidate selected as the
   best of K is judged with a significance adjusted for K (or confirmed on
   fresh data); an uncorrected p on a selected candidate is not a result.
3. **Never confirm on the selection data.** The winner is confirmed on data
   not used to select it — fresh replicates on the held-out split — and the
   *confirmation's* interval, not the selected run's, is the reported
   estimate.
4. **Reconcile the ledger with the plan.** Every trial run is recorded; a
   winner that descends from unreported trials is a forking-path, not
   evidence.

## Decision

Add a first-class **selection contract**: an append-only trial ledger and a
checked `selection.json`; a new skill `skills/selection.py` that counts trials,
applies the selection correction, and records the confirmation; a new gate
`G7`; and an oracle that refuses DECIDE→advance on a *selected* candidate
that has not been confirmed. Stdlib only, deterministic, no network — the
same shape as the rest of the harness.

### 1. Two artifacts: an append-only ledger + a checked record

Mirror the `metrics.json` (per run) / `evaluation.json` (judged) split:

- **`experiments/<name>/trials.json`** (schema `openharness.trials/1`) — the
  *append-only* ledger. Every config scored while searching is a trial:
  `{trial_id, run_id, source: tune|loop, iteration, config, metric, value}`.
  `selection.py --record` appends; nothing rewrites history.
- **`experiments/<name>/selection.json`** (schema `openharness.selection/1`)
  — the *checked* record: which trial won, K (the number of trials), the
  selection/report splits, the correction applied, the adjusted p, and the
  confirmation run-ids. Written once by `selection.py --finalize`.

The ledger is the source; the record cites it. A record whose `trials` count
disagrees with the ledger's length is invalid.

### 2. `skills/selection.py` — the selection engine

```
selection.py --exp <name> --record --run <run-id> [--source tune|loop]
          [--iteration N] [--metric <key>] [--repo-root .]
selection.py --exp <name> --finalize --selected <run-id> --baseline <run-id>
          --confirmation <run-id[,run-id…>] [--metric <key>]
          [--select-split val] [--report-split test]
          [--correction sidak|bonferroni] [--repo-root .]
selection.py --exp <name> --check
```

- `--record` appends a trial (idempotent per run-id) and reads the
  pre-registered plan from `EXP.md` `## Search plan`.
- `--finalize` freezes the selection: K from the ledger, the winning run,
  the candidate p (reused from `evaluate.py`), the **selection-adjusted p**,
  and the confirmation set. It refuses to finalize when K > 1 and no
  confirmation is given.
- `--check` validates `selection.json` against the contract (schema, K vs
  ledger, split discipline, confirmation validity) and exits 1 on a
  violation, so it can gate the loop.

### 3. The selection correction (stdlib)

For a candidate that is the best of K trials scored on the selection split:

- **Šidák** (default) — `p_adj = 1 − (1 − p)^K`. The probability that at
  least one of K independent trials would look at least this good by chance.
- **Bonferroni** — `p_adj = min(1, K·p)`. Simple, conservative; selectable
  via `--correction`.
- **Confirmation** (`K = 1` after a confirmation) — when ≥2 fresh
  confirmation runs exist, their own interval is the reported estimate and
  multiplicity resets to one; the selected run's p is then advisory only.

The record stores both `p_selection` (the candidate's, from `evaluate.py`)
and `p_selection_adjusted`, so a reviewer can see the correction, not just
its result.

### 4. Confirmation is mandatory when anything was searched

- **K = 1** (one pre-registered run, no search): no correction needed; the
  selection record is `not_applicable` with that reason.
- **K > 1** (a sweep or ≥2 loop iterations): the winning config MUST be
  confirmed by ≥1 run, **distinct from every trial and from the selected
  run**, executed on the held-out split *after* selection. The reported
  estimate becomes the confirmation's, not the winner's.

This is the honest price of searching: you may try as many configs as your
budget allows, but the number you tried is recorded and the claim is paid
for with fresh data.

### 5. Pre-registration in `EXP.md`

EXP.md gains a `## Search plan` section: the search space (which
hyperparameters, which ranges) and the planned trial count. `selection.py`
reads it; a trial count exceeding the plan, or trials carrying configs
outside the declared space, are surfaced as a forking-path warning and are
CONCERNS for the auditor. Pre-registration is stated, and its violation is
*visible*, not silently forbidden — the loop still lets you explore.

### 6. Oracle: DECIDE→advance requires a confirmed selection

- A new `selection_ready(expd)` mirrors `evaluation_ready`: `selection.json`
  must exist, parse, match schema `openharness.selection/1`, carry a
  `selected` run-id, a `trials` count agreeing with `trial_ids`, and — when
  `trials > 1` — a non-empty `confirmation` whose run-ids are distinct from
  the trials and resolve to COMPLETE runs on disk.
- `oracle.py decide --outcome=advance` and `oracle.py finish
  --outcome=advance` require it, alongside the existing `evaluation.json`
  requirement. `iterate`, `escalate`, and `stop` are unaffected.
- A new gate **`G7 — Selection & confirmation recorded`** (Before: decide;
  Check: `file:experiments/<name>/selection.json`) gives operators a hook to
  block DECIDE on an unrecorded search.

### 7. `evaluation.json` records the selection it rests on

The evaluation contract gains one field:

```jsonc
"selection": {
  "trials": 20, "select_split": "val", "report_split": "test",
  "selected": "<run-id>", "confirmation": ["<run-id>", "…"],
  "correction": "sidak", "p_selection": 0.004,
  "p_selection_adjusted": 0.077, "confirmed": true
}
```

or `{"not_applicable": "single pre-registered run"}`. An `improved` verdict
that rests on a *selected* candidate (K > 1) with no confirmation, or whose
adjusted p does not survive `alpha`, is demoted to `within-noise` /
`undetermined` by `evaluate.py`.

### 8. `/tune`, `/exp-loop`, analyst, auditor

- **`/tune`** records each point as a trial (`selection.py --record`) and writes
  the search plan; the best config it returns is a *selected* candidate and
  is explicitly labelled one.
- **`/exp-loop`** treats every `iterate` as an additional trial; DECIDE
  `advance` runs `selection.py --check` first.
- **`experiment-analyst`** reads `selection.json` and never reports a
  selected run's selection-split metric as a fresh estimate.
- **`auditor`** gains a "Selection check": K is recorded and reconciled with
  the ledger and the pre-registered plan; confirmation runs exist, are fresh
  (new seeds, distinct from all trials), and are on the held-out split; no
  `improved` claim rests on an unconfirmed, uncorrected selected candidate.

## Alternatives considered

- **Enrich `evaluate.py` to also know K.** Rejected: `evaluate.py` judges one
  candidate against one baseline; loading the whole search history into it
  blurs the "evaluate a candidate" contract. A separate `selection.py` keeps
  search bookkeeping out of the rigor engine, exactly as `compare.py` was
  kept out of `evaluate.py`.
- **Correct only with Bonferroni; skip confirmation.** Rejected: a correction
  makes the p honest but still reports the *selected* (inflated) point
  estimate. Confirmation is what removes the winner's-curse bias from the
  number itself; the two are complementary.
- **Forbid searches entirely (one pre-registered run only).** Rejected: HPO
  is legitimate and necessary; the harness's job is to record and price the
  search, not to outlaw it. Pre-registration + correction + confirmation
  makes searching honest rather than impossible.
- **Store trials inside `evaluation.json`.** Rejected: trials accrue during
  `/tune` and the loop, long before an evaluation exists; an append-only
  ledger needs its own file, and the record then *cites* it (the same reason
  `metrics.json` is separate from `evidence`).
- **Bootstrap the selection correction.** Rejected for the same reason ADR
  0002 rejected it for intervals: with a handful of trials a closed-form
  Šidák/Bonferroni step is honest and cheap; resampling K points invents
  precision.
- **Track K implicitly from `track.py`.** Rejected: a run registry is not a
  *trial* ledger — it cannot tell a scored selection trial from a diagnostic
  run, and it carries no pre-registered plan to reconcile against.

## Consequences

- `openharness-ml` gains one skill (`selection.py`), two artifacts
  (`trials.json`, `selection.json`), one contract
  (`selection-contract.md`), one gate (`G7`), an `EXP.md` section
  (`## Search plan`), an `evaluation.json` field (`selection`), and
  tightened oracle DECIDE/finish guards; `/tune`, `/exp-loop`,
  `experiment-analyst`, and `auditor` are updated.
- A searched experiment can no longer report a headline that is a best-of-K
  artefact: the trial count is recorded, the p is corrected, and the number
  is a fresh confirmation's.
- Multi-trial sweeps will need a confirmation run they did not need before —
  the intended cost, and the point. Single pre-registered runs are unchanged.
- Cost is bounded: stdlib-only, deterministic, no network, no new runtime
  module. `selection.py` and the oracle guard are the bulk of it.

## Phases

1. **P3.1 — contract + trial ledger + selection record.** `selection-
   contract.md`, the `openharness.trials/1` and `openharness.selection/1`
   schemas, the `## Search plan` section in `EXP.md`, gate `G7`, and
   `selection.py --record` / `--check`; oracle `selection_ready` plus the
   DECIDE→advance / finish requirement when `trials > 1`. Tests: missing /
   stub `selection.json` blocks advance; K is counted from the ledger; a
   record disagreeing with the ledger is rejected.
2. **P3.2 — selection correction.** `selection.py --finalize` writes
   `selection.json` with `p_selection`, `p_selection_adjusted`, and the
   correction method. Tests: K = 1 → no correction (`not_applicable`);
   Šidák/Bonferroni match the closed form; the adjusted p rises with K.
3. **P3.3 — confirmation.** `--finalize` refuses K > 1 without a distinct
   confirmation; the confirmation's interval becomes the reported estimate;
   `evaluate.py` records the `selection` field and demotes an unconfirmed or
   non-surviving `improved` verdict. Tests: advance refused without a
   confirmation; confirmation reusing a trial rejected; confirmed →
   `improved` stands.
4. **P3.4 — wiring.** `/tune` records trials and the plan; `/exp-loop`
   counts `iterate` as a trial and runs `selection.py --check` before
   `advance`; `experiment-analyst` and `auditor` consume `selection.json`;
   `evaluate.py --check` also validates selection consistency. Tests: tune
   plan recorded and reconciled; `--check` flags an uncited trial.

Each phase lands on a `chore/*` branch as its own PR per the loop-state/PR
convention; the contract `SELF/blocks/selection-contract.md` and the
`EXP.md`/`GATES.md` template edits land with P3.1.
