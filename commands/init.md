# /init — Initialize the openharness-ml environment

Probe the machine, detect ML frameworks and GPU topology, and write `ENV.md`
from `SELF/ENV.template.md`.

## Context

Run and read:

```
python skills/env_capture.py --probe
```

Also check for dataset locations the user mentions and any existing
`experiments/` or `artifacts/` directories.

## Workflow

1. Run the probe. Record: python version, detected packages (torch,
   tensorflow, jax, transformers, peft, optuna, ...), CUDA/driver/GPU info.
2. Ask the user (single compact turn) for anything the probe cannot know:
   - dataset roots / where datasets live
   - default device policy (`cpu-only-ok` vs `require-gpu`)
   - budget unit preference (`gpu-hours`, `runs`, or both)
   - iteration budget (default 25) and run retention (default 5)
   - framework entrypoint conventions (how their training scripts take config)
   - landmines: driver mismatches, OOM limits, offline package index
3. Write `ENV.md` from `SELF/ENV.template.md`, filling every `<<...>>`.
   Create `artifacts/`, `experiments/`, `baselines/`, `.openharness-ml/`
   (gitignored) as needed.
4. Report a summary: frameworks found, GPU or cpu-only, budget defaults.

## Rules

- Never assume a GPU exists — the probe reports `cuda_available`; if false,
  set device policy accordingly and warn that TRAIN states will be slow.
- Do not install packages. `/init` observes; it does not mutate the env.
