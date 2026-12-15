# AGENTS.md — openharness-ml

AI/ML factory harness. Experiments are the unit of work; skills are
deterministic stdlib-only Python; agents/commands orchestrate.

## Layout

- `commands/` + `.claude/commands/` + `.opencode/commands/` — 10 commands
  (`/init /experiment /tune /finetune /eval /data /model-card /exp-loop
  /challenge-decision /serve`), unprefixed by naming rule.
- `agents/` — data-engineer, model-trainer, experiment-analyst, auditor.
  Auditor never trains or modifies runs/code; write-restricted to AUDIT.md.
- `skills/` — `oracle.py` (state machine), `run_experiment.py`,
  `dataset.py` (freeze + split), `track.py`, `compare.py`,
  `data_audit.py`, `env_capture.py`, `selection.py` (trial ledger +
  selection record), `contract_sync.py` (vendored-contract drift check
  vs upstream).
- `SELF/` — contracts. `blocks/gates|evidence-bundle|loop|audit-verdicts.md`
  are vendored from openharness — do not diverge; sync status in
  CONTRACTS.md.
- `tests/test_skills.py` — stdlib unittest suite.
- `web/` — observer dashboard (Vite + React + TS + Tailwind 4);
  `skills/serve.py` is the stdlib read-only backend (port 7341).
- `sources/` — gitignored local test repos (each own git history).

## Commands

- Tests: `python3 -m pytest tests/ -q` (or `python3 -m unittest`)
- Skill smoke: `python3 skills/<name>.py --help` must exit 0
- CI: `.github/workflows/ci.yml` runs both on Python 3.13

## Conventions

- Python 3.13, stdlib-only for skills (no third-party imports).
- Oracle states: FRAME→GATES→CONFIGURE→TRAIN→EVALUATE→RECORD→DECIDE.
  LOOP.md/LOOP.state.json are written ONLY by oracle.py.
- Every compute run needs a budget line in EXP.md; budgets hard-stop.
- Runs: `runs/<id>/{config.yaml,metrics.json,provenance.json,manifest.json}`.
  Heavy artifacts → gitignored `artifacts/` store, hash-referenced.
- Global flags precede subcommand: `oracle.py --exp X --repo-root . next`.
- `run_experiment.py --metrics-json` must come BEFORE `--entrypoint`
  (argparse REMAINDER swallows trailing args).
- No AI attribution in commits/PRs.
