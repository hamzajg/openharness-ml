# /exp-loop <name> — Run the experiment oracle autonomously

Drive `experiments/<name>/` through the oracle loop within the compute
budget, acting on each directive until DECIDE/finish.

## Arguments

`<name>` — existing experiment (scaffolded via `/experiment` or
`/finetune`).

## Workflow

1. `python skills/oracle.py --exp <name> status` — orient.
2. Loop:
   ```
   python skills/oracle.py --exp <name> next
   ```
   Read the directive and execute it:
   - `FRAME/GATES` directives → edit EXP.md/GATES.md, resolve gates via
     `oracle.py gate` (agent gates inline; human gates → `oracle.py block`
     with a clear note and hand back).
   - `CONFIGURE` → write next `runs/<run-id>/config.yaml` (delegate to
     `model-trainer` for training-code changes).
   - `TRAIN` → `run_experiment.py` with the frozen config; record cost via
     `oracle.py record --run=<id> --cost='{...}'`.
   - `EVALUATE` → `compare.py` + write/update EVALUATION.md (`/eval`).
   - `RECORD` → `track.py register` + `oracle.py record`.
   - `DECIDE` → choose outcome from evidence:
     - `advance` — all success criteria met by VERIFIED runs; run
       `selection.py --exp <name> --check` first (a recorded search must
       reconcile with the plan), and
       `budget.py --exp <name> --check` (spend within cap, or waived), then
       the oracle's own `selection.json`/budget guards apply.
     - `iterate` — unmet but budget remains; propose next config. Each
       `iterate` is an **additional trial**: record it with
       `selection.py --exp <name> --record --run <id> --source loop`
       (`selection-contract.md` §1).
     - `escalate` — contradictory results, UNVERIFIED claims, auditor BLOCK
     - `stop` — budget exhausted or criteria unreachable (reconcile with
       `python skills/budget.py --exp <name>`)
3. Stop conditions: `finish` preconditions met → run auditor (`auditor`
   agent writes AUDIT.md) → `oracle.py finish`. Or `STOP`/`BLOCKED`
   directives → hand back to the human with the loop note.

## Rules

- One `next` call per iteration; never skip states or hand-edit LOOP.*.
- The oracle refuses TRAIN until gates pass and budget remains — do not
  route around it; fix the gate or raise the budget in EXP.md.
- Every iteration must leave evidence: a run dir, an EVALUATION.md update,
  or a recorded gate/decision.
- Every `iterate` is a trial: the search is counted, corrected, and the
  winner confirmed before `advance` (`selection-contract.md`).
- Delegate by role: `data-engineer` for data issues, `model-trainer` for
  entrypoint/config changes, `experiment-analyst` for metric reasoning,
  `auditor` for independent verification.
