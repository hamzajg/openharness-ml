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
3. **Freeze.** Copy the audited data into
   `artifacts/datasets/<data-hash>/` where `<data-hash>` = sha256 over the
   frozen content (compute via `env_capture` helpers or `sha256sum` over a
   manifest of files). Write `CONTRACT.json` inside recording: source,
   hash, row count, schema, splits, audit report path, created timestamp.
   Datasets are immutable — any change = new hash = new version.
4. **Split.** Produce train/val/test splits *inside* the frozen dataset
   dir; record split hashes in CONTRACT.json. The test split is never used
   for tuning.
5. **Reference.** The data-contract hash goes into the experiment's EXP.md
   and satisfies the `G1 — Data contract frozen` gate
   (`file:artifacts/datasets/<hash>/CONTRACT.json`).

## Rules

- No dataset enters an experiment without a content hash — unhashed data
  is a GATES violation.
- PII handling: if EXP.md declares `pii`, the freeze step must document
  redaction/de-identification in CONTRACT.json.
- `data_audit.py` exit 1 = blocking; `--report-only` for inspection.
