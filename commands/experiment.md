# /experiment <name> — Frame and launch a new experiment

Create `experiments/<name>/` from the SELF templates and walk the oracle
from FRAME through GATES to the first configured run.

## Arguments

`<name>` — lowercase, hyphenated. Stable once created.

## Workflow

1. **Scaffold.** Create:
   - `experiments/<name>/EXP.md` from `SELF/blocks/templates/EXP.md`
   - `experiments/<name>/GATES.md` from `SELF/blocks/templates/GATES.md`
   - `experiments/<name>/LOOP.md` from `SELF/blocks/templates/LOOP.md`
   - `experiments/<name>/runs/` (empty)
2. **FRAME.** Interview the user for the EXP.md fields: hypothesis, model/
   config choice, dataset + data-contract hash (must come from `/data` —
   if absent, run `/data` first or leave G1 pending), success criteria vs a
   NAMED baseline, compute budget, privacy/ethics.
3. **GATES.** Fill GATES.md concretely (resolve `<<...>>` paths/hashes).
   Resolve agent-owned gates inline with evidence; human-owned gates
   (`Resolver: human`) stay pending — the loop blocks honestly.
4. **Drive the oracle.** After EXP.md has no placeholders:
   ```
   python skills/oracle.py --exp <name> next
   ```
   Repeat `next` and follow each directive. Use `oracle.py gate` to record
   gate resolutions.
5. **CONFIGURE → TRAIN.** When the oracle says CONFIGURE, write the first
   run's `runs/<run-id>/config.yaml` (or delegate to `model-trainer`).
   When it says TRAIN, execute via:
   ```
   python skills/run_experiment.py --exp <name> --config <cfg> \
     --dataset name=path --seeds '{"python":1}' -- <entrypoint command>
   ```
6. Hand off to `/exp-loop` for autonomous iteration, or `/eval` for a
   one-shot evaluation.

## Rules

- Never edit `LOOP.md`/`LOOP.state.json` by hand — `oracle.py` is the only
  writer.
- Every compute-consuming step requires the EXP.md budget line; the oracle
  enforces it.
- A run without complete provenance is UNVERIFIED and cannot support claims.
