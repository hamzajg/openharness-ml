# Audit Verdicts Contract

> Shared contract — sync with openharness. Do not diverge.
> Vendored from `openharness` delivery-audit semantics
> (`review_delivery` + `delivery-auditor`) and specialized for experiment
> claims.

## Purpose

Independent verification that the claims made about an experiment are
supported by real, checkable evidence. The `auditor` agent re-verifies
everything the deterministic skills report; skills surface findings, the
auditor judges.

## Verdicts

`AUDIT.md` carries exactly one verdict line:

```
AUDIT: PASS | CONCERNS | BLOCK
```

- **PASS** — every checked claim verified; evidence complete.
- **CONCERNS** — claims verifiable but evidence weak, incomplete, or
  borderline (e.g., small sample, unquantified nondeterminism, dirty-tree
  run unflagged). Experiment may proceed only with the concerns recorded.
- **BLOCK** — claims unsupported, leakage found, provenance missing on a
  claim-bearing run, artifact hash mismatch, or contract violation. The
  experiment cannot `finish` without a human override recorded in EXP.md.

The template line `AUDIT: PASS | CONCERNS | BLOCK` is not a filled verdict.

## What the auditor verifies

1. **Run existence & identity** — the run dir exists; `git_sha`,
   `config.yaml`, and `provenance.json` resolve to real objects; the SHA
   is an ancestor-or-equal of the recorded state.
2. **Held-out discipline** — the evaluation split was not used for tuning;
   no metric in EVALUATION.md comes from a train/val split mislabeled as
   test. Leakage findings → BLOCK.
3. **Statistical meaningfulness** — deltas vs baseline checked via
   `compare.py` (effect size + significance); "improvement" within noise →
   CONCERNS at minimum.
4. **Provenance completeness** — runs supporting claims have all five
   reproducibility sections; missing → run is UNVERIFIED → any claim
   resting on it is unsupported → BLOCK.
5. **Artifact integrity** — `manifest.json` hashes re-verify; missing
   referenced artifacts flagged per artifact-contract severity.
6. **Budget honesty** — compute spent matches the EXP.md budget line;
   overruns without a recorded decision → CONCERNS/BLOCK.

## Independence rules

- The auditor never trains, never modifies runs, `metrics.json`,
  `provenance.json`, `config.yaml`, `GATES.md`, `EXP.md` success criteria,
  or any training code. It may write only `AUDIT.md` (and its own notes).
- It never audits work it implemented in the same session — says so and
  stops.
- It does not trust LOOP.md, EVALUATION.md, commit messages, or skill
  output as evidence; the run directories and artifacts are the evidence.
- A `BLOCK` verdict stops the loop (`oracle.py decide --outcome=escalate`).
  `PASS` and accepted `CONCERNS` allow `finish`.

## Findings format

```
## Findings
- [BLOCK|CONCERN|INFO] <finding> — evidence: <path/run-id>
## Dismissed
- <finding> — <reason it was checked and rejected>
## Unverified
- <claim that could not be checked> — <what was missing>
AUDIT: <verdict>
```

Dismissed and unverified items are recorded, never silently dropped.
