# /data <name> — Dataset ingest, audit, freeze, and split

Turn raw data into a frozen, hashed, versioned dataset that GATES can
reference.

## Arguments

`<name>` — dataset/experiment name (lowercase-hyphenated).

## Workflow

1. **Ingest.** Locate the source data (user-provided path, download with
   user approval). Never mutate the source in place.
2. **Audit.** Run:
   ```
   python skills/data_audit.py --data <file> --schema <schema.json> \
     --label-col <col> --reference <prior-version-or-split> --out <report>
   ```
   Blocking findings (schema violation, train/test leakage) must be
   resolved or escalated before freezing.
3. **Freeze.** Copy the audited data into a content-addressed version:
   ```
   python skills/dataset.py freeze --source <path> --name <name> \
     --schema <schema.json> --report <audit.json> [--pii] --repo-root .
   ```
   This writes `artifacts/datasets/<content-sha>/{CONTRACT.json, data/}`
   where `<content-sha>` = sha256 over the explicit frozen file list
   (metadata excluded). It **refuses** (exit 2) to freeze when the audit
   report contains a blocking finding. Datasets are immutable — any change
   = new content hash = new version.
4. **Split.** Record the train/val/test partition as membership:
   ```
   python skills/dataset.py split --dataset <content-sha> \
     --strategy stratified|group|temporal|random --seed <int> \
     [--label-col <col>] [--group-col <col>] [--time-col <col>] \
     [--ratios 0.8/0.1/0.1] --repo-root .
   ```
   This writes `split.json` and stamps its `split_sha256` into
   `CONTRACT.json`. The splitter **refuses** rather than emit a split it
   cannot defend (group/temporal leakage). The test split is never used
   for tuning.
5. **Reference.** Reference the dataset from the run — provenance records
   `content_sha256` **and** `split_sha256`:
   ```
   --dataset <name>=artifacts/datasets/<content-sha>#train
   ```
   Both hashes go into EXP.md and satisfy the
   `G1 — Data contract frozen` gate
   (`file:artifacts/datasets/<hash>/CONTRACT.json`). Two runs are
   comparable only when they share both hashes (`skills/compare.py`).

## Rules

- No dataset enters an experiment without a content hash — unhashed data
  is a GATES violation, and the run is marked UNVERIFIED.
- Data must also be partitioned: a run consuming data with no split
  manifest is UNVERIFIED (data-contract.md §6).
- Verify a frozen dataset at any time:
  `python skills/data_audit.py --dataset <content-sha>` re-hashes the
  frozen files and the split membership against `CONTRACT.json`.
- PII handling: if EXP.md declares `pii`, the freeze step must document
  redaction/de-identification in CONTRACT.json.
- `data_audit.py` exit 1 = blocking; `--report-only` for inspection.
