# Gates Contract

> Shared contract — sync with openharness. Do not diverge.
> Vendored from `openharness` (`SELF/blocks/delivery-loop.md`, gates
> semantics) and specialized for experiment preconditions. Semantic changes
> belong upstream first.

## Purpose

A gate is a precondition that must be satisfied before a phase of the
experiment loop can start — the thing an ML experiment needs *before*
compute is spent: a frozen data contract, a verified GPU, a reproducible
baseline, a privacy/ethics review.

## Declaration

`experiments/<exp-name>/GATES.md` declares each gate as `## G<n> — <title>`
with fields:

| Field | Values |
|---|---|
| `Before` | `frame` · `configure` · `train` · `evaluate` · `record` · `decide` |
| `Type` | `decision` · `artifact` · `external` · `technical` · `quality` · `data` |
| `Owner` | role responsible for satisfying it |
| `Resolver` | `human` (a person must decide/provide) · `agent` (agent can satisfy) |
| `Blocking` | `yes` · `no` (advisory: reported, never blocks) |
| `Check` | `manual` · `file:<repo-relative-path>` · `section:<path>#<heading>` · `command:<exact command>` |
| `Why` | which hypothesis / success criterion depends on it |

## Status

Status lives in `LOOP.md` / `LOOP.state.json`: `pending` · `met` ·
`waived` · `failed`.

- `met` requires `--evidence`; `file:` checks are verified by the oracle
  (the file must exist and, for known artifacts like `EXP.md`, must not
  contain unfilled `<<...>>` placeholders), `command:` checks are run by
  the agent and the output recorded — the oracle never executes
  repo-provided commands.
- `waived` requires `--waived-by` and `--note`; only a human can waive.
- Overdue gates keep blocking: a pending `Before: train` gate still blocks
  TRAIN even if later states were reached out of order.
- An invalid `Before` value blocks every phase until fixed.
- Advisory gates (`Blocking: no`) are surfaced in `status` but never block.
- Compute budget is itself a gate concern: TRAIN and any action that spends
  GPU/CPU-hours requires a non-empty `Compute budget:` line in `EXP.md`
  (see `reproducibility-contract.md` / oracle hard stop).

## Invariants

- A blocking gate stops its phase; the agent resolves `agent` gates inline
  and blocks for `human` gates — it never self-approves a human gate or a
  waiver.
- `oracle.py` is the only writer of gate status; hand-edits to `LOOP.md`
  gate rows are overwritten on the next oracle call.
