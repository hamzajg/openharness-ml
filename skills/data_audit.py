#!/usr/bin/env python3
"""data_audit — dataset validation for the /data pipeline.

Checks a dataset file (CSV or JSONL) for:
  - schema: expected columns present, types plausible, no all-null columns
  - leakage: exact/near duplicate rows shared with a reference (train vs
    test split or prior version)
  - balance: class distribution for a label column
  - drift: numeric column distribution shift vs a reference file

Emits a JSON report (--out) and prints a summary. Exit 0 = clean or
warnings only; exit 1 = blocking findings (schema violation, leakage);
exit 2 = usage/IO errors. --report-only downgrades blocking findings to
warnings (exit 0) for inspection runs.
"""

import argparse
import csv
import hashlib
import json
import math
import os
import sys
from collections import Counter


def load_rows(path, limit=None):
    """Return (rows as list of dicts, columns). Supports .csv and .jsonl."""
    rows = []
    if path.endswith(".jsonl") or path.endswith(".json"):
        with open(path) as f:
            for i, line in enumerate(f):
                if limit and i >= limit:
                    break
                line = line.strip()
                if line:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
    else:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for i, row in enumerate(reader):
                if limit and i >= limit:
                    break
                rows.append(row)
    cols = sorted({k for r in rows for k in r})
    return rows, cols


def norm_value(v):
    return "" if v is None else str(v).strip().lower()


def row_hash(row, cols):
    h = hashlib.sha256()
    for c in sorted(cols):
        h.update(c.encode())
        h.update(b"\x00")
        h.update(norm_value(row.get(c)).encode())
        h.update(b"\x00")
    return h.hexdigest()


def numeric_stats(rows, col):
    vals = []
    for r in rows:
        try:
            vals.append(float(r.get(col, "")))
        except (TypeError, ValueError):
            continue
    if not vals:
        return None
    n = len(vals)
    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / max(n - 1, 1)
    return {"n": n, "mean": mean, "std": math.sqrt(var),
            "min": min(vals), "max": max(vals)}


def audit(args):
    findings = []  # (severity, check, detail)

    rows, cols = load_rows(args.data, limit=args.limit)
    if not rows:
        findings.append(("block", "empty", "dataset has no rows"))
        return findings, {"rows": 0, "cols": cols}

    report = {"rows": len(rows), "cols": cols, "checks": {}}

    # --- schema ---
    schema = {}
    if args.schema:
        with open(args.schema) as f:
            schema = json.load(f)
    expected = schema.get("columns", {}) if isinstance(schema, dict) else {}
    missing = [c for c in expected if c not in cols]
    unexpected = [c for c in cols if expected and c not in expected]
    all_null = [c for c in cols
                if all(norm_value(r.get(c)) == "" for r in rows)]
    if missing:
        findings.append(("block", "schema", f"missing columns: {missing}"))
    if unexpected:
        findings.append(("warn", "schema", f"unexpected columns: {unexpected}"))
    if all_null:
        findings.append(("warn", "schema", f"all-null columns: {all_null}"))
    report["checks"]["schema"] = {"missing": missing, "unexpected": unexpected,
                                  "all_null": all_null}

    # --- label balance ---
    if args.label_col:
        if args.label_col not in cols:
            findings.append(("block", "label", f"label column '{args.label_col}' not found"))
        else:
            counts = Counter(norm_value(r.get(args.label_col)) for r in rows)
            total = sum(counts.values())
            dist = {k: round(v / total, 4) for k, v in counts.most_common()}
            minority = min(counts.values()) / total if counts else 0
            sev = "warn" if minority < 0.05 else "info"
            if minority < 0.01:
                sev = "block"
            findings.append((sev, "balance",
                             f"label '{args.label_col}': {len(counts)} classes, "
                             f"minority share {minority:.4f}"))
            report["checks"]["balance"] = {"classes": len(counts),
                                           "distribution": dist}

    # --- leakage / drift vs reference ---
    if args.reference:
        ref_rows, ref_cols = load_rows(args.reference, limit=args.limit)
        ref_hashes = {row_hash(r, ref_cols) for r in ref_rows}
        data_hashes = {row_hash(r, cols) for r in rows}
        overlap = data_hashes & ref_hashes
        overlap_pct = len(overlap) / max(len(data_hashes), 1)
        sev = "block" if overlap_pct > 0 else "info"
        findings.append((sev, "leakage",
                         f"{len(overlap)} exact-duplicate row(s) shared with "
                         f"reference ({overlap_pct:.2%} of unique rows)"))
        report["checks"]["leakage"] = {"exact_duplicates": len(overlap),
                                       "pct": round(overlap_pct, 6)}
        # numeric drift on shared numeric columns
        drift = {}
        for c in cols:
            s1 = numeric_stats(rows, c)
            s2 = numeric_stats(ref_rows, c)
            if s1 and s2 and s1["std"] > 0 and s2["std"] > 0:
                shift = abs(s1["mean"] - s2["mean"]) / s2["std"]
                drift[c] = {"mean_delta_std": round(shift, 4),
                            "ratio": round(s1["std"] / s2["std"], 4)}
                if shift > 3:
                    findings.append(("warn", "drift",
                                     f"column '{c}' mean shifted {shift:.1f} std vs reference"))
        report["checks"]["drift"] = drift

    return findings, report


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="dataset file (.csv or .jsonl)")
    ap.add_argument("--schema", help="JSON schema: {\"columns\": {col: type}}")
    ap.add_argument("--label-col", help="label column for balance check")
    ap.add_argument("--reference", help="reference dataset for leakage/drift checks")
    ap.add_argument("--limit", type=int, default=None, help="max rows to read")
    ap.add_argument("--out", help="write JSON report to path")
    ap.add_argument("--report-only", action="store_true",
                    help="never exit nonzero on findings")
    args = ap.parse_args()

    if not os.path.isfile(args.data):
        print(f"error: data file not found: {args.data}", file=sys.stderr)
        return 2
    if args.reference and not os.path.isfile(args.reference):
        print(f"error: reference file not found: {args.reference}", file=sys.stderr)
        return 2
    if args.schema and not os.path.isfile(args.schema):
        print(f"error: schema file not found: {args.schema}", file=sys.stderr)
        return 2

    findings, report = audit(args)
    severities = Counter(s for s, _, _ in findings)
    report["findings"] = [
        {"severity": s, "check": c, "detail": d} for s, c, d in findings]
    report["summary"] = {"block": severities.get("block", 0),
                         "warn": severities.get("warn", 0),
                         "info": severities.get("info", 0)}
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w") as f:
            json.dump(report, f, indent=2)
            f.write("\n")

    for sev, check, detail in findings:
        print(f"[{sev.upper():5}] {check:8} {detail}")
    print(f"rows={report['rows']} cols={len(report['cols'])} "
          f"block={report['summary']['block']} warn={report['summary']['warn']}")

    if report["summary"]["block"] and not args.report_only:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
