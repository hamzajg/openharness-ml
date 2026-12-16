# ADR 0006 — Compute budget enforcement

Status: proposed · 2026-12-16 · relates to
`SELF/blocks/gates.md`, `SELF/blocks/loop.md`,
`SELF/blocks/audit-verdicts.md`, `SELF/blocks/templates/EXP.md`,
`SELF/blocks/templates/GATES.md`, `commands/eval.md`,
`commands/exp-loop.md`, `agents/experiment-analyst.md`,
`agents/model-trainer.md`, `agents/auditor.md`, `skills/oracle.py`,
`skills/run_experiment.py`, `CONTRACTS.md`

## Context

The loop declares a compute budget in `EXP.md ## Compute budget`;
`oracle.parse_budget` reads it, `frame_ready` refuses FRAME without a
parseable amount, `budget_exceeded` reports the first unit at or over its
cap, and `derive` emits a `STOP` directive before starting a run when the
cap is reached. That is *declaration with a pre-TRAIN warning*.

But the warning is where it stops. Four promises the loop makes about
compute are never *enforced* by any code:

- **"Budget hard-stops."** `budget_exceeded` is consulted only on the
  TRAIN path of `derive`. Neither `decide --outcome=advance` nor
  `finish --outcome=advance` checks the budget, so a loop can spend past
  its cap and still advance — the STOP directive is a suggestion an
  operator can walk past.
- **"Compute spent matches the budget line."** Spend lives in
  `LOOP.state.json`'s `compute_used`, mutated in place by
  `oracle.py record`. There is no per-run cost record, so the spend is not
  reconcilable: the auditor cannot re-derive it, and a run directory does
  not say what it cost.
- **"Be honest."** `record --cost` accepts a JSON blob, reads only
  `gpu-hours`/`cpu-hours`, and ignores every other key without error. A
  negative value silently *reduces* `compute_used`. Under-counting is a
  typo away and leaves no trace.
- **"Estimated cost per run."** The `EXP.md` field exists and no skill
  reads it. A single run projected to blow the cap is started anyway,
  because the check is `used >= limit` *after* the fact, never
  `used + estimate > limit` before it.

The failure this invites: an experiment declares 20 gpu-hours, twelve runs
at ~2 hours each quietly reach 24, `derive` stops offering TRAIN, and the
operator records `decide --outcome=advance` anyway — the claim advances on a
budget that was exceeded, and nothing in the loop says so. The budget is
declarative, not enforced.

### What expert practice requires

Compute-governance practice (job schedulers, CI spend caps, and budgeting
ledgers) converges on four rules.

1. **Record cost per unit of work.** Each run carries what it cost, in the
   run's own directory, so spend is a property of the evidence — not a
   running number someone maintains by hand.
2. **Derive the ledger; never hand-maintain it.** The total is a sum over
   recorded costs. If it can be typed in, it can drift from the runs.
3. **Enforce the cap at the decision boundary.** A budget is exceeded or it
   is not; the stage that *advances the claim* is where that fact must
   block, not a pre-flight warning.
4. **Fail loudly on a violation.** An overrun without a recorded waiver is a
   first-class finding that stops the loop — not a footnote.

## Decision

Turn the compute budget from a *declared line with a warning* into an
*enforced ledger*: a per-run `cost.json`; validated `--cost` input; an
`oracle`-derived ledger that no longer hand-increments; a `budget.json`
reconciliation artifact produced by a new `skills/budget.py`; an oracle
guard that refuses DECIDE→advance past the cap; and a new gate `G10`.
Stdlib only, deterministic, no network — the same shape as the rest of the
harness.

### 1. Per-run cost record

Every recorded run carries its cost in its own directory —
`experiments/<exp>/runs/<run-id>/cost.json` (schema
`openharness.cost/1`):

```jsonc
{
  "schema": "openharness.cost/1",
  "run_id": "<run-id>",
  "units": {"gpu-hours": 2.0, "runs": 1},   // reported cost; "runs" is always 1
  "wall_seconds": 7183.2,                    // from metrics.json _wall_seconds
  "report": "reported"                        // reported | unreported
}
```

`units.runs` is always `1` (a recorded run is one run). GPU/CPU-hours are
recorded only when explicitly reported; when a run is recorded with no
`--cost`, `units` holds only `runs` and `report` is `unreported` — an
*explicit* "not reported", never a silent zero that pretends to be a
measurement. The run directory is self-describing: it says what it cost.

### 2. Validated cost input

`oracle.py record --cost '<json>'` validates before it writes:

- every key is a known unit (`gpu-hours`, `cpu-hours`, `runs`);
- every value is a number `>= 0`.

An unknown unit or a negative value is a usage error (exit 2), not a
silently-ignored key. `runs` is supplied implicitly and must not be passed.

### 3. A derived ledger

`compute_used` becomes a *function of the recorded runs*, not a counter
`record` mutates:

- `runs` = the number of recorded runs;
- `gpu-hours` / `cpu-hours` = the sum of those units across recorded
  `cost.json` files.

`oracle.py` recomputes the ledger from the run directories on demand
(one source of truth, exactly as the reproduction identity is derived from
`provenance.json`). A `cost.json` edited after the fact is a contract
violation the ledger reflects, not hides.

### 4. Reconciliation artifact and skill

A new `skills/budget.py` reconciles the ledger against the declared budget
and writes `experiments/<exp>/budget.json` (schema
`openharness.budget/1`):

```jsonc
{
  "schema": "openharness.budget/1",
  "experiment": "<name>",
  "budget": {"gpu-hours": 20.0, "runs": 30},
  "spent": {"gpu-hours": 24.0, "runs": 12},
  "remaining": {"gpu-hours": -4.0, "runs": 18},
  "projected": {"gpu-hours": 26.0},       // spent + Estimated cost per run
  "over": ["gpu-hours"],                  // units at or over cap
  "waiver": null,                          // recorded reason, or null
  "verdict": "over"                        // ok | over
}
```

`budget.py --check` validates `budget.json` against the live ledger and
`EXP.md` and exits `7` on a violation (`0` within cap · `7` over/violation ·
`2` usage/data error). Usage:

```bash
python skills/budget.py --exp <name>            # write budget.json
python skills/budget.py --check --exp <name>    # validate; exit 7 on overrun
```

### 5. Enforcement at the decision boundary

- `oracle.budget_ready(expd, state)` mirrors `evaluation_ready` /
  `selection_ready` / `robustness_ready` / `reproducibility_ready`: when a
  declared unit is at or over its cap and no budget waiver is recorded, it
  returns False.
- `oracle.py decide --outcome=advance` and `oracle.py finish
  --outcome=advance` require it, alongside the existing guards. `iterate`,
  `escalate`, and `stop` are unaffected — an overrun therefore routes to
  `stop` or to a recorded waiver, never silently to `advance`.
- A **budget waiver** is an explicit line in `EXP.md ## Compute budget`
  (`Waiver: <reason>`) — the same "recorded override, not a silent pass"
  shape as the audit override. A waiver makes the overrun a recorded fact.
- The pre-TRAIN guard is tightened from `used >= limit` to
  `used + estimate > limit` using `Estimated cost per run` (when declared),
  so a run projected to blow the cap is not started. Absent an estimate the
  existing hard-stop stands.
- A new gate **`G10 — Budget within cap`** (Before: decide; Check:
  `file:experiments/<name>/budget.json`) gives operators a hook.

### 6. Wiring

`/eval` step 6 validates `budget.json`; `exp-loop` treats a budget refusal
as terminal (`stop`, not `iterate`); `experiment-analyst` reports overruns
in `EVALUATION.md`; `model-trainer` never starts an unprojected run;
`auditor`'s existing "Budget honesty" check (§6 of `audit-verdicts.md`) is
made machine-checkable by re-deriving the ledger from `cost.json`.

## Alternatives considered

- **Keep `compute_used` a counter; just add a DECIDE check.** Rejected: the
  counter can drift from the runs (a missed `record`, a hand edit), so the
  check would enforce a number, not the evidence. Deriving from `cost.json`
  makes spend reconcilable.
- **Store cost in `LOOP.state.json` only.** Rejected: `LOOP.state.json` is
  loop state, overwritten and reset (`oracle.py reset`); a cost record must
  survive a reset and travel with the run. It belongs in the run directory.
- **Block on projected overrun only (no per-run record).** Rejected:
  projection without a ledger cannot detect the overrun that already
  happened, which is the case that invalidates the claim.
- **Make every unit mandatory per run.** Rejected: GPU-hours are not
  reliably measurable from inside a run; demanding them forces fabricated
  numbers. `runs` is always known; the rest is honestly `unreported` when
  not given.
- **A harness-set default budget.** Rejected: the affordable budget is
  domain- and hardware-specific; the experiment must declare it, exactly as
  the reproduction tolerance and the robustness floor are pre-registered.
- **Exit nonzero from `oracle decide` on overrun.** Rejected as a breaking
  change: `decide` already returns `2` for every refused advance; a distinct
  spend code belongs to the standalone `budget.py --check`, mirroring how
  `reproduce.py` owns its verdict exit codes.

## Consequences

- `openharness-ml` gains one artifact kind (`cost.json`), one record
  (`budget.json`), one skill (`budget.py`), one gate (`G10`), an `EXP.md`
  `Waiver:` line, and a tightened oracle DECIDE/finish guard.
- A claim can no longer advance on an exceeded budget without a recorded
  waiver: the spend travels with the runs, and the ledger is derived, not
  maintained.
- Under-counting becomes hard: unknown units and negative values are
  rejected, and an unreported cost is a recorded fact rather than a zero.
- Existing experiments are unaffected until they exceed their declared cap;
  a within-budget loop sees only a new advisory gate definition.
- Cost is a few dozen stdlib lines and one small artifact; bounded,
  deterministic, no new runtime dependency.

## Phases

1. **P6.1 — per-run cost record + validated input.** `cost.json` written by
   `oracle.py record --cost`; known-unit / non-negative validation; the
   ledger derived from the recorded `cost.json` files. Tests: a negative cost
   is rejected; an unknown unit is rejected; `cost.json` is written and its
   `units` match the ledger; an unreported run records `report: unreported`
   and contributes only `runs`.
2. **P6.2 — `budget.py` + `budget.json`.** The derived ledger reconciliation,
   `over`/`remaining`/`projected`, the `ok | over` verdict, `--check`, and
   exit codes `0/7/2`. Tests: a within-cap ledger is `ok`; an over-cap ledger
   is `over` and `--check` exits 7; `projected` adds the per-run estimate;
   `waiver` is surfaced; an unreadable experiment is exit 2.
3. **P6.3 — oracle guard, gate, and wiring.** `budget_ready` for a
   declared-but-exceeded budget; gate `G10`; the projected pre-TRAIN guard;
   `decide`/`finish` refusal without a waiver; `/eval`, `exp-loop`,
   `experiment-analyst`, `model-trainer`, and `auditor` consume the ledger.
   Tests: advance refused when over budget and unwaived; advance allowed with
   a recorded waiver; `G10` blocks DECIDE; a projected overrun blocks TRAIN;
   a within-budget loop is unaffected.

Each phase lands on a `chore/*` branch as its own PR per the loop-state/PR
convention.
