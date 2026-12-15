#!/usr/bin/env python3
"""dataset — freeze a dataset into a content-addressed, immutable version.

Freeze copies source data into `artifacts/datasets/<content-sha>/data/` and
writes `CONTRACT.json` recording the content hash over an *explicit file
list* (metadata files are excluded, so re-freezing is stable and a re-run
of the audit never changes a dataset's identity).

Split support and audit-time integrity checks land in later phases; see
ADR 0001 (`docs/adr/0001-dataset-contract-and-splits.md`) and
`SELF/blocks/data-contract.md`.

Usage:
  dataset.py freeze --source <path> --name <name> [--schema <json>]
                    [--report <audit.json>] [--pii] [--repo-root .]

Exit 0 on success; 2 on usage/IO error or a blocking audit report.
Deterministic: same source content -> same content_sha256. No network.
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_capture  # noqa: E402

CONTRACT_SCHEMA = "openharness.dataset/1"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def gather_data_files(source):
    """Return [(abs_path, rel_path)] for a file, or a directory tree."""
    if os.path.isfile(source):
        return [(source, os.path.basename(source))]
    entries = []
    for root, dirs, names in os.walk(source):
        dirs.sort()
        for n in sorted(names):
            fp = os.path.join(root, n)
            entries.append((fp, os.path.relpath(fp, source)))
    return entries


def content_hash(entries):
    """sha256 over sorted (relpath, file-sha256) — the frozen-data identity.

    Deliberately not a directory walk: the subject is an explicit file list,
    so CONTRACT.json / audits / split manifests never enter the hash.
    """
    h = hashlib.sha256()
    for rel, sha in sorted(entries):
        h.update(rel.encode())
        h.update(b"\x00")
        h.update(sha.encode())
        h.update(b"\n")
    return h.hexdigest()


def freeze(args):
    src = args.source
    if not os.path.exists(src):
        print(f"error: source not found: {src}", file=sys.stderr)
        return 2

    report = None
    if args.report:
        if not os.path.isfile(args.report):
            print(f"error: report not found: {args.report}", file=sys.stderr)
            return 2
        with open(args.report) as f:
            report = json.load(f)
        blocks = (report.get("summary") or {}).get("block", 0)
        if blocks:
            print(f"error: audit report has {blocks} blocking finding(s) — "
                  "resolve or escalate before freezing", file=sys.stderr)
            return 2

    files = gather_data_files(src)
    if not files:
        print(f"error: no data files under {src}", file=sys.stderr)
        return 2
    entries = [(rel, env_capture.file_hash(fp)) for fp, rel in files]
    sha = content_hash(entries)

    dest = os.path.join(args.repo_root or ".", "artifacts", "datasets", sha)
    data_dir = os.path.join(dest, "data")
    # Idempotent: identical content resolves to the same version.
    if not os.path.isdir(data_dir):
        os.makedirs(data_dir, exist_ok=True)
        for fp, rel in files:
            out = os.path.join(data_dir, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copyfile(fp, out)

    audits = os.path.join(dest, "audits")
    os.makedirs(audits, exist_ok=True)
    if args.schema:
        if not os.path.isfile(args.schema):
            print(f"error: schema not found: {args.schema}", file=sys.stderr)
            return 2
        shutil.copyfile(args.schema, os.path.join(audits, "schema.json"))
    if args.report:
        shutil.copyfile(args.report, os.path.join(audits, "report.json"))

    contract = {
        "schema": CONTRACT_SCHEMA,
        "name": args.name,
        "content_sha256": sha,
        "files": [{"path": f"data/{rel}", "sha256": s,
                   "bytes": os.path.getsize(os.path.join(data_dir, rel))}
                  for rel, s in entries],
        "source": {"origin": src},
        "audit_report": "audits/report.json" if args.report else None,
        "pii": {"declared": bool(args.pii)},
        "splits": [],
        "created": utc_now(),
    }
    if isinstance((report or {}).get("rows"), int):
        contract["rows"] = report["rows"]
    with open(os.path.join(dest, "CONTRACT.json"), "w") as f:
        json.dump(contract, f, indent=2, sort_keys=True)
        f.write("\n")

    print(f"frozen {args.name}: content_sha256={sha} dir={dest}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["freeze"], help="freeze")
    ap.add_argument("--source", required=True, help="source file or directory")
    ap.add_argument("--name", required=True, help="dataset name (lowercase-hyphenated)")
    ap.add_argument("--schema", help="schema JSON to record under audits/")
    ap.add_argument("--report", help="data_audit.py JSON report; blocks if it has blocks")
    ap.add_argument("--pii", action="store_true", help="declare PII present (handling required)")
    ap.add_argument("--repo-root", default=".", help="repo root (default: cwd)")
    args = ap.parse_args()
    return freeze(args)


if __name__ == "__main__":
    sys.exit(main())
