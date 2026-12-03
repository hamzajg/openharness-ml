# Evidence Bundle Contract

> Shared contract — sync with openharness. Do not diverge.
> Vendored from `openharness` (`SELF/blocks/evidence.md`, ADR 0007) and
> specialized for runs: **a run IS an evidence bundle.**

## Purpose

Makes "the metric improved" a reviewable object instead of a sentence: one
run directory per execution, with an authoritative manifest, the resolved
config, the metrics, the provenance, and the logs. Every claim in
`EVALUATION.md`, `MODEL-CARD.md`, or an experiment verdict must point to a
run directory that satisfies this contract.

## Layout

```
experiments/<exp-name>/runs/<run-id>/     # committed portion
├── config.yaml        # resolved config, frozen at run start
├── metrics.json       # metric key → value (+ optional per-split breakdown)
├── provenance.json    # see reproducibility-contract.md
├── manifest.json      # artifact hash references (see artifact-contract.md)
├── logs/              # stdout/stderr of the entrypoint (small; large → artifacts/)
└── plots/             # small summary plots (< 1 MB each)
```

`<run-id>` is `<UTC-timestamp>-<short-hash>` — unique, sortable, no
renames.

## What a run must contain to count as evidence

| Requirement | Enforced by |
|---|---|
| `config.yaml` present, unmodified after run start | `run_experiment.py` copies it; auditor diff-checks |
| `metrics.json` parses and is non-empty | `run_experiment.py` |
| `provenance.json` complete per reproducibility-contract | `run_experiment.py` marks run `UNVERIFIED` otherwise |
| `manifest.json` present; every listed artifact hash-verifies | auditor re-hashes |
| Entrypoint log present | `run_experiment.py` |

A run missing any requirement is **UNVERIFIED** and cannot support claims.

## Rules

- The run directory is the unit of evidence — there is no separate bundle
  format. `EVALUATION.md` tables cite run-ids, not adjectives.
- Secrets are never written into runs: `run_experiment.py` redacts
  token-shaped strings in logs before storing (same redaction families as
  openharness evidence: `Authorization`, cookies, passwords, API keys,
  tokens, private keys, JWTs, JSON secrets).
- A claim of improvement requires the compared runs to share a dataset
  hash and a comparable config lineage; `compare.py` flags incomparable
  pairs.
- No hidden state: metrics must be emitted by the entrypoint through the
  documented convention (`METRIC key=value` stdout lines or a JSON
  callback file). Hand-edited `metrics.json` invalidates the run.

## Invariants

- Evidence is produced at run time, not reconstructed later.
- `verify`-equivalent checks are split: `run_experiment.py` enforces
  structure at write time; the `auditor` agent re-verifies hashes, SHAs,
  and claims independently.
- Nothing in this contract schedules or launches compute — the agent
  orchestrates, the skills record.
