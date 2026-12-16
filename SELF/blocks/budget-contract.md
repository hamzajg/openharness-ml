# Compute Budget Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every run produced under this harness.
> Design: `docs/adr/0006-compute-budget-enforcement.md`.

## Principle

> **A budget that cannot be reconciled against the runs is a number, not a
> control. Spend must be a property of the evidence.**

Every experiment declares a compute budget in `EXP.md ## Compute budget`. The
loop must stop spending — and must refuse to advance a claim — when the budget
is exhausted, unless a waiver is recorded.

## The budget line

`EXP.md ## Compute budget` declares units and amounts:

```markdown
## Compute budget
- Budget: 8 gpu-hours | 20 runs        # unit:amount pairs, one line
- Waiver: <reason>                     # optional; the only way an overrun is allowed
- Used so far: oracle tracks this — do not hand-edit
- Estimated cost per run: <...>
```

`oracle.parse_budget` reads the amounts; `frame_ready` refuses FRAME without a
parseable one. A `Waiver:` line is the recorded override that lets an overrun
stand — the same "recorded override, not a silent pass" shape as the audit
override.

## The per-run cost record (P6.1)

Every recorded run carries `runs/<run-id>/cost.json` (schema
`openharness.cost/1`):

```jsonc
{
  "schema": "openharness.cost/1",
  "run_id": "<run-id>",
  "units": {"gpu-hours": 2.0, "runs": 1},   // "runs" is always 1
  "wall_seconds": 7183.2,                    // from metrics.json _wall_seconds
  "report": "reported"                        // reported | unreported
}
```

- `units.runs` is always `1` (a recorded run is one run).
- gpu-hours/cpu-hours are recorded only when explicitly reported; with no
  `--cost` the record is `report: unreported` — an explicit "not reported",
  never a silent zero that pretends to be a measurement.
- `oracle.py record --cost '<json>'` validates before it writes: keys are
  known units (`gpu-hours`, `cpu-hours`), every value is a number `>= 0`, and
  `runs` is implicit and may not be passed. An unknown unit or a negative is a
  usage error (exit 2), never a silently-ignored key.

The run directory is self-describing: it says what it cost.

## The derived ledger (P6.1)

`compute_used` is derived from the recorded runs' `cost.json` — never
hand-maintained (ADR 0006 §3):

- `runs` = the number of recorded runs;
- `gpu-hours` / `cpu-hours` = the sum of those units across the records.

One source of truth: the run directories. A `cost.json` edited after the fact
is a contract violation the ledger reflects, not hides.

## Reconciliation (P6.2)

`skills/budget.py` reconciles the ledger against the declared budget and
writes `experiments/<exp>/budget.json` (schema `openharness.budget/1`):

```jsonc
{
  "schema": "openharness.budget/1",
  "experiment": "<name>",
  "budget": {"gpu-hours": 20.0, "runs": 30},
  "spent": {"gpu-hours": 24.0, "runs": 12},
  "remaining": {"gpu-hours": -4.0, "runs": 18},
  "projected": {"gpu-hours": 26.0},   // spent + Estimated cost per run
  "over": ["gpu-hours"],              // units at or over cap
  "waiver": null,                      // recorded reason, or null
  "verdict": "over"                    // ok | over
}
```

`budget.py --check` validates `budget.json` against the live ledger and
`EXP.md`, exiting `7` on a violation (`0` within cap · `7` over/violation ·
`2` usage/data error).

## Enforcement (P6.3)

- `oracle.budget_ready` refuses DECIDE→advance when a declared unit is at or
  over its cap and no waiver is recorded; gate **`G10 — Budget within cap`**
  blocks it.
- A projected overrun (`spent + Estimated cost per run > cap`, when an
  estimate is declared) blocks TRAIN, so a single run cannot silently blow
  the cap.

## Violations

| Violation | Consequence |
|---|---|
| No cost record for a recorded run | Ledger counts `runs` only; the gap is visible, never a silent zero |
| Unknown unit / negative `--cost` | Usage error (exit 2); nothing recorded |
| Over cap without a waiver | DECIDE→advance refused; gate `G10` blocks |
| `cost.json` edited after the fact | Contract violation; the derived ledger reflects it |
| Projected overrun ignored | TRAIN refused |

## Implementation status

- **P6.1** — per-run `cost.json`, validated `--cost`, derived ledger. Shipped.
- **P6.2** — `skills/budget.py` + `budget.json` (reconciliation, `--check`,
  exit 7). Shipped.
- **P6.3** — oracle `budget_ready` guard, gate `G10`, projected TRAIN guard,
  wiring. Shipped.

## Rationale

Compute is the one resource the loop physically spends. A budget checked only
*before* a run, and only as a directive an operator can walk past, governs
nothing: the overrun that matters is the one that already happened, and it is
invisible when spend lives in a hand-maintained counter. Recording cost per
run makes spend a property of the evidence; deriving the ledger makes it
reconcilable; enforcing the cap at the decision boundary makes the budget a
control. The same shape — capture, reconcile, enforce — the reproducibility
and robustness pillars use.
