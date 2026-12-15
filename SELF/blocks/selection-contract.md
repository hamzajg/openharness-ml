# Selection Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every experiment whose claim rests on a candidate chosen by search
> (a `/tune` sweep, or an `exp-loop` that iterated).
> Design record: `docs/adr/0003-selection-rigor.md`.

## Principle

> **A winner chosen as the best of K is not a result until K is recorded,
> the significance is corrected for it, and the winner is confirmed on data
> it was not selected on.**

`evaluation-contract.md` judges one candidate against one baseline. This
contract makes the *search that produced that candidate* a recorded fact, so
the loop cannot report a best-of-K artefact as though it were a single
pre-registered experiment.

## Two artifacts

- **`experiments/<name>/trials.json`** (schema `openharness.trials/1`) — the
  *append-only* ledger. Every config scored while searching — each `/tune`
  point, each loop iteration — is one trial. `selection.py --record` appends;
  history is never rewritten.
- **`experiments/<name>/selection.json`** (schema `openharness.selection/1`)
  — the *checked* record: which trial won, K, the splits, the correction
  applied, the adjusted p, and the confirmation run-ids. Written once by
  `selection.py --finalize`.

The ledger is the source; the record cites it. A record whose `trials` count
disagrees with the ledger's length is invalid.

## `trials.json` (schema `openharness.trials/1`)

```jsonc
{
  "schema": "openharness.trials/1",
  "experiment": "name",
  "planned": 24,                 // from EXP.md ## Search plan (pre-registration)
  "metric": "accuracy",          // the metric trials are ranked by
  "trials": [
    {"trial_id": "t1", "run_id": "<run-id>", "source": "tune",  // tune|loop
     "iteration": 0, "value": 0.83}
  ]
}
```

## `selection.json` (schema `openharness.selection/1`)

```jsonc
{
  "schema": "openharness.selection/1",
  "experiment": "name",
  "generated": "<UTC timestamp>",
  "metric": "accuracy",
  "select_split": "val",         // where trials were scored
  "report_split": "test",        // the held-out split the claim is made on
  "trials": 20,                  // K — must equal trial_ids length and the ledger
  "trial_ids": ["<run-id>", "…"],
  "selected": "<run-id>",        // the winning trial (must be in trial_ids)
  "correction": "sidak",         // sidak | bonferroni | none   (P3.2)
  "p_selection": 0.004,          // candidate p, from evaluate.py  (P3.2)
  "p_selection_adjusted": 0.077, // after correction over K      (P3.2)
  "confirmation": ["<run-id>", "…"],  // ≥1 fresh run, K>1        (P3.3)
  "confirmed": true              //                              (P3.3)
}
```

When there was no search (`trials <= 1`) the record is
`{"not_applicable": "single pre-registered run"}` — absence is a recorded
fact, never a silent gap (the same rule as `evaluation-contract.md`).

## Rules

### 1. The search is counted

Every config scored to choose a candidate is a trial in the ledger. K is the
ledger's length. A candidate selected as the best of K is a *selected*
candidate, and only a selected candidate needs a `selection.json`.

### 2. The plan is pre-registered and reconciled

`EXP.md` carries a `## Search plan` section (the search space and the planned
trial count), authored before the search. `selection.py` records `planned` in the
ledger; a ledger longer than the plan, or trials outside the declared space,
is a forking-path warning and CONCERNS for the auditor.

### 3. The correction is stated (P3.2)

A selected candidate's p is corrected for K: **Šidák** (`1 − (1 − p)^K`,
default) or **Bonferroni** (`min(1, K·p)`). The record stores both the raw
`p_selection` and `p_selection_adjusted`, so the correction is visible, not
merely applied.

### 4. Confirmation is mandatory when K > 1 (P3.3)

The winning config is re-run on the **held-out split**, in run(s) **distinct
from every trial and from the selected run**, *after* selection. With ≥2
confirmation runs their own interval is the reported estimate and multiplicity
resets to one; the selected run's adjusted p is then advisory. A selected
candidate without a confirmation cannot support an `improved` verdict.

### 5. Selection is recorded before DECIDE advances

`oracle.py decide --outcome=advance` and `oracle.py finish --outcome=advance`
require a valid `selection.json` whenever the ledger records K > 1. Gate
`G7 — Selection & confirmation recorded` (Before: decide) gives operators the
same hook. `iterate`, `escalate`, and `stop` are unaffected.

## Violations

| Violation | Consequence |
|---|---|
| K > 1 with no `selection.json` | DECIDE→advance refused |
| `selection.json.trials` disagrees with the ledger | record invalid; refused |
| `selected` not among the trials | record invalid; refused |
| Selected candidate with no distinct confirmation (K > 1) | `improved` demoted; BLOCK (P3.3) |
| `improved` verdict on an uncorrected selected p | demoted to `within-noise` (P3.2) |
| Trials beyond the pre-registered plan | CONCERNS in audit |

## Rationale

The failure this contract prevents: a sweep of twenty configs is ranked by
validation accuracy, the winner is confirmed on the test split the whole loop
was steered against, and `evaluation.json` reports a clean, corrected,
per-slice `improved` — that is nonetheless a best-of-K artefact. Every stage
is honest; the composition is not. Recording K, correcting the p for it, and
paying for the claim with a fresh confirmation makes the search honest
without outlawing it.

## How it interlocks

- **evaluation-contract.md** — `evaluation.json` carries a `selection` block
  citing this record; a selected `improved` verdict is demoted unless
  confirmed and corrected (P3.3).
- **data-contract.md** — the confirmation and the trials share the dataset
  signature (content + split hash); a differing signature is INCOMPARABLE.
- **reproducibility-contract.md** — trials and confirmations are ordinary
  runs; an UNVERIFIED run cannot be a trial or a confirmation.
- **audit-verdicts.md** — the `auditor` reconciles K with the plan and the
  ledger, and checks that confirmations are fresh and held-out.
- **gates.md** — carries `G7 — Selection & confirmation recorded`, satisfied
  by `file:experiments/<name>/selection.json`.

## Implementation status

- **P3.1** — contract + trial ledger + selection record (`selection-
  contract.md`, `trials.json` / `selection.json` schemas, `EXP.md` `## Search
  plan`, gate `G7`, `selection.py --record` / `--finalize` / `--check`, oracle
  `selection_ready` guard). Shipped.
- **P3.2** — selection correction (`selection.py --finalize` writes
  `correction` / `p_selection` / `p_selection_adjusted`; Šidák default,
  `--correction bonferroni`; `--check` verifies the adjusted p matches the
  stated correction over K; K ≤ 1 records `not_applicable`). Shipped.
- **P3.3** — confirmation requirement + `evaluation.json` `selection` block.
  `selection.py --finalize` requires a distinct `--confirmation` when K > 1;
  oracle `selection_ready` requires the confirmation to resolve to COMPLETE
  runs; `evaluate.py` cites the record and demotes an unconfirmed selected
  `improved` verdict, reporting the confirmation's estimate. Shipped.
- **P3.4** — wiring (`/tune` records each point as a trial and pre-registers
  the plan; `/exp-loop` counts every `iterate` as a trial and runs
  `selection.py --check` before `advance`; `selection.py --check` reconciles K
  with the plan as a forking-path warning; `evaluate.py --check` validates the
  `selection` block and flags a selection run-id absent from `EVALUATION.md`;
  `experiment-analyst` and `auditor` consume `selection.json`). Shipped.
