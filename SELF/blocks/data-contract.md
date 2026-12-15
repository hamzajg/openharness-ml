# Data Contract

> ML-specific contract — not shared with openharness. Owned by openharness-ml.
> Scope: every dataset consumed by an experiment or run.
> Design record: `docs/adr/0001-dataset-contract-and-splits.md`.

## Principle

> **Data is a frozen, hashed, leak-checked artifact with a recorded
> partition. A number produced on data that cannot be identified, or whose
> train/test boundary is unknown, is not evidence.**

Every run's `provenance.json` must reference its data by hash and its split
by hash. Data that is unhashed, unpartitioned, or mutated after freeze
cannot support any claim, decision, or acceptance.

## Two hashes

A dataset has two independent identities; both travel in provenance.

- **`content_sha256`** — the identity of the frozen raw data. Computed over
  an **explicit file list** (sorted relpath + per-file sha256), never by
  walking the directory. Metadata files (`CONTRACT.json`, audit reports,
  split manifests) are excluded, so re-running the audit never changes the
  dataset's identity.
- **`split_sha256`** — the identity of one partition assignment, computed
  over the canonical membership rendering. A dataset may hold several
  splits, each with its own hash.

Two runs are comparable only when they share **both** hashes
(`skills/compare.py`); sharing a `content_sha256` is not enough.

## Layout

```
artifacts/datasets/<content-sha>/     ← gitignored, content-addressed
├── CONTRACT.json      # metadata — excluded from content_sha256
├── data/              # frozen raw files — the content_sha256 subject
├── audits/            # data_audit report + schema (excluded)
└── split.json         # membership manifest + split_sha256 (excluded)
```

Only the hashes in `CONTRACT.json` travel in git; the bytes stay in the
gitignored `artifacts/` store (artifact-contract.md).

## `CONTRACT.json` (schema `openharness.dataset/1`)

```jsonc
{
  "schema": "openharness.dataset/1",
  "name": "imdb-reviews",
  "content_sha256": "…",
  "rows": 50000,                          // when known (from the audit report)
  "files": [{"path": "data/reviews.csv", "sha256": "…", "bytes": 8123}],
  "source": {"origin": "<path or url>"},
  "audit_report": "audits/report.json",   // or null
  "pii": {"declared": false, "found": [], "redacted": [], "method": null},
  "splits": [{"strategy": "stratified", "seed": 1337,
              "manifest": "split.json", "split_sha256": "…"}],
  "created": "<UTC timestamp>"
}
```

## `split.json` (schema `openharness.dataset.split/1`)

Records *membership*, not copies: which rows belong to each split, keyed by
a stable content hash (not a row index, not a `train.csv`/`val.csv`
duplicate of the data).

```jsonc
{
  "schema": "openharness.dataset.split/1",
  "dataset": "<content-sha>",
  "strategy": "stratified",              // stratified|group|temporal|random
  "seed": 1337,
  "label_col": "label",
  "group_col": null,
  "time_col": null,
  "ratios": {"train": 0.8, "val": 0.1, "test": 0.1},
  "counts": {"train": 40000, "val": 5000, "test": 5000},
  "members": {"train": ["<row-key>", …], "val": […], "test": […]},
  "split_sha256": "…"
}
```

`<row-key>` is the stable row hash (sorted columns, normalized values), so
identity is content-based and order-independent.

## Rules

### 1. Freeze is immutable

A dataset version is identified by content. Any change — including "fixing
one label" — produces a new `content_sha256` and a new version. Mutating a
frozen dataset in place is a BLOCK; the mutation is caught when the frozen
files are re-hashed at audit time.

### 2. Freeze refuses blocking findings

`dataset.py freeze` refuses (exit 2) when the supplied `data_audit.py`
report contains a blocking finding. Data enters a version only after it
passes audit.

### 3. Splits are recorded and reproducible

The train/val/test assignment is produced once, seeded, and stored as
membership. Splitting at train time from a bare RNG does not satisfy this
contract: the same `(content_sha256, strategy, seed, ratios)` must
reproduce the same `split_sha256` on any machine.

### 4. The splitter will not emit a leaky split

- **`group`** — a `--group-col` value appears in exactly one split; too few
  groups for the ratios → refuse rather than leak.
- **`temporal`** — every train timestamp precedes every val/test timestamp.
- **`stratified`** — label proportions per split match the requested ratios
  within a recorded tolerance.
- **`random`** — the honest fallback, recorded as such so it can be
  challenged.

### 5. The audit re-derives every guarantee

`data_audit.py` independently re-checks the split's guarantees (group /
temporal exclusivity), scans for exact and near-duplicate leakage across
the boundary, enforces typed schema (types, ranges, null rates), and scans
for PII. It also re-hashes the frozen files against `CONTRACT.json`, so a
mutated or hand-edited dataset is caught without re-running anything.

### 6. Provenance references data by hash

A run is COMPLETE only when every dataset ref carries a non-null `sha256`
(and the `split_sha256` it consumed) with no error, and
`preprocessing_hash` is present whenever a dataset is consumed. A run that
genuinely consumes no data says so explicitly (`EXP.md` declares
`## Data — none`); an empty or unhashed `dataset_refs` otherwise marks the
run UNVERIFIED.

## Violations

| Violation | Consequence |
|---|---|
| Freezing with a blocking audit finding | Command refuses (exit 2) |
| Frozen file mutated / hand-edited | BLOCK (content hash mismatch at audit) |
| Splitter emits a leaky split (group/temporal) | BLOCK |
| Near-duplicate row across train/test | BLOCK |
| PII declared but unredacted matches present | BLOCK |
| Run consumes data with no hash, or no split manifest | Run is UNVERIFIED |
| Two runs compared on different split hashes | INCOMPARABLE, not compared |

## Rationale

The failure this contract prevents: an `EVALUATION.md` reports "+3.1%", the
data shuffled between runs, paraphrased duplicates straddled the
train/test boundary, and nobody can establish what was actually measured.
Hashing makes a dataset permanent; a split manifest makes the partition
permanent; leak checks make the comparison honest.

## How it interlocks

- **reproducibility-contract.md** requires a data hash and split hash in
  provenance → this contract defines what those hashes mean.
- **artifact-contract.md** defines the content-addressed `artifacts/`
  store and the git/artifact split → this contract's datasets obey it.
- **gates.md** carries `G1 — Data contract frozen`, satisfied by
  `file:artifacts/datasets/<hash>/CONTRACT.json`.

## Implementation status

- **P1.1** — `dataset.py freeze` + `CONTRACT.json`. Shipped.
- **P1.2** — `dataset.py split` + `split.json`. Shipped.
- **P1.3** — `data_audit.py` hardening (typed schema, near-dup, PII,
  integrity re-hash). Shipped.
- **P1.4** — provenance/`compare.py` wiring (`provenance_complete` data
  clause, split-aware signature, `/data` + gate `G1`, auditor check).
  Shipped.
