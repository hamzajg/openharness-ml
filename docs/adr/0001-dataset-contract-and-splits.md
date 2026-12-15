# ADR 0001 — Dataset contract and reproducible splits

Status: accepted · 2026-12-15 · relates to `SELF/blocks/reproducibility-contract.md`,
`SELF/blocks/artifact-contract.md`, `/data`, `skills/data_audit.py`,
`skills/env_capture.py`, `skills/compare.py`

Amended 2026-12-15: the dedicated `dataset.py verify` verb is deferred;
content-hash re-verification is folded into `data_audit.py` (see §5, §7).

## Context

`openharness-ml` already makes two claims machine-checkable: a run's
provenance must be complete to count as evidence
(`reproducibility-contract.md`), and heavy artifacts are content-addressed
so a claim can never outlive its bytes (`artifact-contract.md`). The
*model* path is well covered. The *data* path is not.

The `/data` command describes ingest → audit → freeze → split → reference,
but nothing implements freeze or split, and the pieces that exist are
weaker than the contracts they are supposed to uphold:

- **No freeze skill.** `artifacts/datasets/<hash>/CONTRACT.json` is
  described in `/data` and read by `env_capture.build_provenance`, but no
  skill ever writes it. `env_capture` will happily fall back to a
  directory-walk hash, which includes metadata files and changes whenever
  anything inside the directory moves.
- **`data_audit.py` checks presence, not meaning.** It verifies columns
  *exist*, not that their values parse to the declared type, stay in
  range, or respect a null-rate bound. Its docstring promises
  "exact/near duplicate" detection but only computes exact row hashes. It
  has no concept of group or temporal leakage, and no PII scan.
- **`provenance_complete` cannot fail on data.**
  `prov.get("data", {}).get("dataset_refs") is not None` is always true —
  `build_provenance` always sets the key (to a possibly empty list). A run
  over an unhashed dataset, with no split and no preprocessing hash, is
  still marked COMPLETE. This directly contradicts the reproducibility
  contract's own violation table ("Unhashed dataset → BLOCK").
- **Splits are unnamed.** `/data` says to "record split hashes in
  CONTRACT.json", but nothing defines what a split *is*, so
  `compare.py.dataset_signature` can only compare the top-level dataset
  hash. Two runs can share a dataset hash, partition it differently, and
  still be reported as comparable.

The failure this invites: a headline number in `EVALUATION.md` that
traces to real code and a real seed, but to data that shuffled, leaked, or
was partitioned differently than the baseline — and no stage in the loop
can catch it.

### What expert practice actually requires

Surveyed practice (dataset versioning, experiment trackers, ML
reproducibility literature) converges on five rules.

1. **Data is a versioned, immutable artifact.** A dataset version is
   identified by content, never by a mutable path. Any change — including
   "fixing one label" — is a new version.
2. **Partitioning is a recorded artifact, not a runtime side effect.**
   The train/val/test assignment is produced once, seeded, and stored, so
   it is identical every time the run re-executes. Splitting inside the
   training script from a bare `random.seed()` satisfies neither
   reproducibility nor comparability.
3. **Leakage is a property of the split, enforced where the split is
   made.** Exact-duplicate leakage is the easy case; the ones that
   actually destroy results are *near*-duplicates (paraphrases, template
   text) and *entity/group* or *temporal* leakage (the same subject, or
   the future, on both sides of the boundary).
4. **Quality and ethics are gated at freeze time.** Types, ranges, null
   rates, and PII are checked before the data is frozen, and the checks
   are recorded, not merely run.
5. **"Complete provenance" must refuse unhashed, unpartitioned data.**
   Otherwise the contract is a formality.

## Decision

Introduce a first-class **dataset contract**: a new skill
`skills/dataset.py` that freezes and splits data into content-addressed
`artifacts/datasets/<hash>/`, a new ML-owned contract
`SELF/blocks/data-contract.md` that makes the rules normative, a hardened
`skills/data_audit.py`, and a tightened `env_capture.provenance_complete`.
Stdlib only, deterministic, no network — the same shape as the rest of the
harness.

### 1. Two hashes, not one

Separate *what the data is* from *how it was partitioned*:

- **`content_sha256`** — the identity of the frozen raw data. Computed
  over an **explicit file list** (sorted relpath + per-file sha256),
  excluding all metadata files (`CONTRACT.json`, `split.json`, the audit
  report). Hashing the directory by walking it — today's fallback — is
  rejected: it silently folds in metadata and makes the hash unstable.
- **`split_sha256`** — the identity of one partition assignment. Hash over
  the canonical membership rendering (split name + sorted member keys). A
  dataset can have several splits; each carries its own hash.

A run is comparable to another only if they share **both** hashes. This is
the fix for the `compare.py` gap: sharing a `content_sha256` is not enough.

### 2. `skills/dataset.py` — freeze and split

```
dataset.py freeze --source <path|file> --name <name> [--schema <json>]
                  [--report <data_audit.json>] [--pii] --repo-root .
dataset.py split  --dataset <content-sha> --strategy stratified|group|temporal|random
                  --label-col <col> [--group-col <col>] [--time-col <col>]
                  --seed <int> [--ratios 0.8/0.1/0.1] --repo-root .
```

- `freeze` copies the source into `artifacts/datasets/<content-sha>/data/`,
  computes `content_sha256` over that explicit file list, and writes
  `CONTRACT.json`. It **refuses** (exit 2) to freeze when the supplied
  audit report has a `block` finding.
- `split` writes `split.json` (the membership manifest, §3) and records
  `split_sha256` back into `CONTRACT.json`. It **refuses** when the
  requested strategy cannot honour its own leakage constraint (§4).

A dedicated `verify` verb is deferred. Integrity is still checked: at audit
time `data_audit.py --dataset <content-sha>` re-hashes the frozen files and
the split membership and compares them to `CONTRACT.json`, so a mutated or
hand-edited dataset is caught without re-running anything (§5).

Layout (gitignored; only `CONTRACT.json`'s hash travels in git):

```
artifacts/datasets/<content-sha>/
├── CONTRACT.json     # metadata — excluded from content_sha256
├── data/             # frozen raw files — the content_sha256 subject
├── audits/report.json# data_audit output — excluded
└── split.json        # membership manifest + split_sha256 — excluded
```

`CONTRACT.json` (schema `openharness.dataset/1`):

```jsonc
{
  "schema": "openharness.dataset/1",
  "name": "imdb-reviews",
  "content_sha256": "…",                 // sha256 over data/ (files[] below)
  "rows": 50000,
  "files": [{"path": "data/reviews.csv", "sha256": "…", "bytes": 8123}],
  "schema_ref": "audits/schema.json",
  "source": {"origin": "<path or url>", "captured_at": "…"},
  "audit_report": "audits/report.json",
  "pii": {"declared": true, "found": ["email"], "redacted": ["email"], "method": "…"},
  "splits": [{"strategy": "stratified", "seed": 1337, "manifest": "split.json",
              "split_sha256": "…"}],
  "created": "…"
}
```

### 3. Split manifest — membership, not copies

`split.json` records *which rows* belong to each split by a stable
content key, not by row index (indices move when the file is re-sorted)
and not by writing `train.csv`/`val.csv`/`test.csv` (that duplicates data
and mutates the frozen layout):

```jsonc
{
  "schema": "openharness.dataset.split/1",
  "dataset": "<content-sha>",
  "strategy": "stratified",              // stratified|group|temporal|random
  "seed": 1337,
  "label_col": "label",
  "group_col": null,                     // required when strategy=group
  "time_col": null,                      // required when strategy=temporal
  "ratios": {"train": 0.8, "val": 0.1, "test": 0.1},
  "counts": {"train": 40000, "val": 5000, "test": 5000},
  "members": {"train": ["<row-key>", …], "val": […], "test": […]},
  "split_sha256": "…"                    // over sorted members per split
}
```

`<row-key>` reuses `data_audit.row_hash` (sorted columns, normalized
values) so identity is content-based and order-independent. Determinism is
explicit: the same `(content_sha256, strategy, seed, ratios)` reproduces
the same `split_sha256` on any machine.

### 4. Leakage guarantees, enforced at split time

The splitter's contract is that it will not emit a split it cannot defend:

- **`group`** — a `--group-col` value appears in exactly one split. If the
  group count is too small for the requested ratios, `split` refuses
  rather than leaking.
- **`temporal`** — every train timestamp precedes every val/test
  timestamp; no future rows train the model that is scored on them.
- **`stratified`** — label proportions in each split match the requested
  ratios within a stated tolerance; the observed proportions are recorded
  in `split.json`.
- **`random`** — the honest fallback, used only when neither grouping nor
  ordering is meaningful; the choice is recorded so a reviewer can
  challenge it.

### 5. `data_audit.py` hardening

Keep the interface; make the checks mean something.

- **Schema, typed.** Accept a richer schema —
  `{"columns": {col: {"type": "int|float|str|bool|category", "min":…,
  "max":…, "allowed":[…], "nullable": bool, "max_null_rate": float}}}` —
  while still accepting the legacy `{col: "type"}` string form. Verify each
  value parses to its type, lies within `[min,max]`/`allowed`, and that the
  null rate is within bound. Type violation, out-of-range, or
  over-rate nulls are blocking.
- **Near-duplicate detection.** Replace exact-only hashing with shingled
  similarity: normalize a row to token shingles, sketch each row
  (min-hash bands), and compare candidate pairs at a Jaccard threshold
  (default 0.9). Exact duplicates are the threshold-1.0 case. Near-dups
  **across** the train/test boundary are blocking; near-dups within a
  single file are a warning with a count.
- **Group / temporal leakage cross-check.** Given `--group-col` or
  `--time-col` and the split manifest, assert the split's own guarantees
  hold. This re-derives the guarantee independently of `dataset.py`, so a
  bug in the splitter cannot silently pass.
- **PII scan.** Regex detectors (email, phone, national-ID-like,
  credit-card-shaped with Luhn, IPv4) run per column and report counts. If
  the experiment declares PII and unredacted matches remain, it is
  blocking; otherwise a warning with the column list.
- **Frozen-dataset integrity.** Given `--dataset <content-sha>` instead of
  `--data`, re-hash the frozen files and the split membership and compare
  them to `CONTRACT.json`; any mismatch is blocking. This is the audit-time
  substitute for the deferred `dataset.py verify`.

Exit semantics are unchanged: 0 clean/warnings, 1 blocking, 2 usage/IO;
`--report-only` downgrades blocking to warnings for inspection.

### 6. Tighten `provenance_complete`

Replace the always-true dataset check with rules that can actually fail
(`reproducibility-contract.md` §4):

- Every dataset ref must carry a **non-null `sha256`** and no `error`.
- Each ref must name the **split** consumed (`train`/`val`/`test`), and,
  when the run's data path uses splits, a **`split_sha256`**.
- `preprocessing_hash` must be present whenever a dataset is consumed.
- A run that genuinely consumes no data must say so explicitly
  (experiment `EXP.md` declares `## Data — none`); an empty or unhashed
  `dataset_refs` otherwise marks the run UNVERIFIED.

The gate stays the same in spirit — a run is COMPLETE only when all five
contract sections resolve to real objects — but data is no longer the
section that can never fail.

### 7. Wiring

- `/data` step 3–4 call `dataset.py freeze` then `dataset.py split`;
  step 5 satisfies gate `G1 — Data contract frozen` with
  `file:artifacts/datasets/<hash>/CONTRACT.json`.
- `env_capture.build_provenance` prefers `CONTRACT.json.content_sha256`
  (already an extension point) and additionally records `split_sha256`
  from the split manifest.
- `compare.py.dataset_signature` extends its signature to
  `(content_sha256, split_sha256)` so runs partitioned differently are
  reported `INCOMPARABLE`, not compared.
- The `auditor` agent gains a data-contract check: run
  `data_audit.py --dataset <content-sha>` and confirm the reported hashes
  resolve.

### 8. The contract itself

The rules above become normative in a new ML-owned contract
`SELF/blocks/data-contract.md` (same tier as `artifact-contract.md` — not
shared with `openharness`, so no "Shared contract" header). It states the
five principles, the two-hash model, the split-manifest schema, the
leakage guarantees, the violation table (unhashed freeze → BLOCK; split
guarantee broken → BLOCK; near-dup across boundary → BLOCK; PII declared
but present → BLOCK; missing split manifest on a claim-bearing run →
CONCERNS), and how it interlocks with `reproducibility-contract.md` and
`artifact-contract.md`.

## Alternatives considered

- **Hash the whole dataset directory.** Simplest to write, but folds
  metadata, audit reports and split manifests into the identity — so
  re-running the audit changes the dataset's hash, and freezing is no
  longer stable. Rejected; an explicit file list is barely more code and
  is correct.
- **Materialize `train.csv`/`val.csv`/`test.csv`.** Convenient for a
  training script, catastrophic for the contract: it duplicates every row,
  the frozen directory grows per split, and "which split" leaks back into
  file layout. A membership manifest keeps splits as data *about* the data.
- **Store the split manifest in git.** The manifest is small text and git
  is a fine home; but it is only meaningful next to the bytes it
  partitions, and the byte store is gitignored. Keep it in the artifact
  store; the *hash* is what travels in `CONTRACT.json` and `EXP.md`.
- **Trust `seed` + row counts instead of recording membership.** Cheap,
  and wrong the moment the file is re-sorted, a row is added, or the
  splitting function changes. Membership is the only form that survives a
  re-execution.
- **A full MinHash/SimHash library.** Pulls a dependency into a
  stdlib-only harness for a check that min-hash bands implement in a few
  dozen lines. Rejected for the same reason the harness avoids PyYAML.
- **Do data hardening later, ship the pipeline loop first.** The loop's
  integrity depends on the data contract more than on any other stage: a
  fast loop over leaky data produces confident wrong answers. It is the
  first pillar, not a polish item.

## Consequences

- `openharness-ml` gains one skill (`dataset.py`), one contract
  (`data-contract.md`), a hardening pass on `data_audit.py`, and a real
  data clause in `provenance_complete` and `compare.py`.
- Data becomes a reviewable object: a reviewer can read `CONTRACT.json`,
  re-run `dataset.py verify` and `data_audit.py`, and know whether a claim
  stands on frozen, leak-checked, reproducibly partitioned data.
- `provenance_complete` becomes stricter, so some existing synthetic smoke
  runs will need an explicit `## Data — none` marker — the intended cost of
  making the contract mean something.
- Cost is bounded: stdlib-only, deterministic, no network, no new runtime
  module. `dataset.py` and the audit additions are the bulk of it.

## Phases

1. **P1.1 — freeze.** `dataset.py freeze` + `CONTRACT.json` (content hash
   over an explicit file list) + the `data-contract.md`. Tests: stable hash
   across re-freeze, metadata excluded, tamper detected at audit time.
2. **P1.2 — split.** `dataset.py split` (stratified/group/temporal/random)
   + `split.json` + `split_sha256`; refuse-on-unhonorable-guarantee. Tests:
   determinism across seeds, group and temporal guarantees.
3. **P1.3 — audit.** Typed schema, near-duplicate similarity, group/temporal
   cross-check, PII scan; keep legacy schema form. Tests: type/range/null
   blocks, near-dup across boundary, PII declared-but-present.
4. **P1.4 — wiring.** `provenance_complete` data clause, `compare.py`
   signature, `/data` and gate `G1`, auditor check. Tests: unhashed dataset
   → UNVERIFIED, split-mismatch → INCOMPARABLE.

Each phase lands on a `chore/*` branch as its own PR per the
loop-state/PR convention; the contract `SELF/blocks/data-contract.md`
lands with P1.1.
