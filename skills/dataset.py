#!/usr/bin/env python3
"""dataset — freeze and split data into content-addressed versions.

  freeze  copy source data into artifacts/datasets/<content-sha>/data/ and
          write CONTRACT.json with the content hash over an *explicit file
          list* (metadata excluded, so re-freezing is stable).
  split   record a train/val/test partition as membership (not copies) in
          split.json and stamp its hash into CONTRACT.json. Strategies:
          stratified | group | temporal | random — each seeded and
          deterministic; the splitter refuses rather than leaks.

Audit-time integrity checks and provenance wiring land in later phases;
see ADR 0001 (`docs/adr/0001-dataset-contract-and-splits.md`) and
`SELF/blocks/data-contract.md`.

Usage:
  dataset.py freeze --source <path> --name <name> [--schema <json>]
                    [--report <audit.json>] [--pii] [--repo-root .]
  dataset.py split  --dataset <content-sha>
                    --strategy stratified|group|temporal|random
                    [--label-col <col>] [--group-col <col>] [--time-col <col>]
                    --seed <int> [--ratios 0.8/0.1/0.1] [--repo-root .]

Exit 0 on success; 2 on usage/IO error or a refused operation.
Deterministic: same inputs -> same hashes. No network.
"""

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_capture  # noqa: E402
import data_audit  # noqa: E402

CONTRACT_SCHEMA = "openharness.dataset/1"
SPLIT_SCHEMA = "openharness.dataset.split/1"
SPLITS = ("train", "val", "test")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------
# freeze
# --------------------------------------------------------------------------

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


# --------------------------------------------------------------------------
# split
# --------------------------------------------------------------------------

def load_frozen_rows(dataset_dir):
    """Read every file under <dataset_dir>/data into (rows, sorted cols)."""
    data_dir = os.path.join(dataset_dir, "data")
    rows, cols = [], set()
    for root, dirs, names in os.walk(data_dir):
        dirs.sort()
        for n in sorted(names):
            r, c = data_audit.load_rows(os.path.join(root, n))
            rows.extend(r)
            cols.update(c)
    return rows, sorted(cols)


def row_key(row, cols):
    return data_audit.row_hash(row, cols)


def split_hash(members):
    """Canonical hash of a partition assignment (split name + sorted keys)."""
    h = hashlib.sha256()
    for name in SPLITS:
        h.update(name.encode())
        h.update(b"\n")
        for k in sorted(members.get(name, [])):
            h.update(k.encode())
            h.update(b"\n")
    return h.hexdigest()


def parse_ratios(text):
    parts = text.split("/")
    if len(parts) != len(SPLITS):
        raise ValueError("ratios must be train/val/test, e.g. 0.8/0.1/0.1")
    vals = {name: float(p) for name, p in zip(SPLITS, parts)}
    if any(v < 0 for v in vals.values()):
        raise ValueError("ratios must be non-negative")
    if abs(sum(vals.values()) - 1.0) > 1e-6:
        raise ValueError("ratios must sum to 1.0")
    return vals


def _counts(n, ratios):
    n_test = int(round(n * ratios["test"]))
    n_val = int(round(n * ratios["val"]))
    n_train = n - n_val - n_test
    return n_train, n_val, n_test


def _assign_by_ratio(keys, ratios):
    a, b, _ = _counts(len(keys), ratios)
    return keys[:a], keys[a:a + b], keys[a + b:]


def split_random(rows, cols, ratios, seed):
    rng = random.Random(seed)
    keys = sorted(row_key(r, cols) for r in rows)
    rng.shuffle(keys)
    tr, va, te = _assign_by_ratio(keys, ratios)
    return {"train": tr, "val": va, "test": te}


def split_stratified(rows, cols, label_col, ratios, seed):
    rng = random.Random(seed)
    by_label = {}
    for r in rows:
        by_label.setdefault(data_audit.norm_value(r.get(label_col)), []).append(
            row_key(r, cols))
    members = {s: [] for s in SPLITS}
    for label in sorted(by_label):
        keys = sorted(by_label[label])
        rng.shuffle(keys)
        tr, va, te = _assign_by_ratio(keys, ratios)
        members["train"] += tr
        members["val"] += va
        members["test"] += te
    return members


def split_group(rows, cols, group_col, ratios, seed):
    groups = {}
    for r in rows:
        groups.setdefault(data_audit.norm_value(r.get(group_col)), []).append(
            row_key(r, cols))
    gvals = sorted(groups)
    nonzero = sum(1 for v in ratios.values() if v > 0)
    if len(gvals) < nonzero:
        raise ValueError(f"{len(gvals)} group(s) cannot populate {nonzero} "
                         "non-empty splits without leaking")
    rng = random.Random(seed)
    rng.shuffle(gvals)
    total = len(rows)
    targets = {s: int(round(total * ratios[s])) for s in SPLITS}
    members = {s: [] for s in SPLITS}
    order = [s for s in SPLITS if ratios[s] > 0] + [s for s in SPLITS if ratios[s] == 0]
    idx = 0
    for name in order:
        while idx < len(gvals) and len(members[name]) < targets[name]:
            members[name] += groups[gvals[idx]]
            idx += 1
    # Anything left (targets reached early) joins the largest split.
    while idx < len(gvals):
        biggest = max(SPLITS, key=lambda s: len(members[s]))
        members[biggest] += groups[gvals[idx]]
        idx += 1
    return members


def split_temporal(rows, cols, time_col, ratios, seed):
    def key(r):
        s = data_audit.norm_value(r.get(time_col))
        try:
            return (0, float(s), "")
        except ValueError:
            if not s:
                raise ValueError(f"empty value in time column '{time_col}'")
            return (1, 0.0, s)

    keys = [k for _, k in sorted((key(r), row_key(r, cols)) for r in rows)]
    tr, va, te = _assign_by_ratio(keys, ratios)
    return {"train": tr, "val": va, "test": te}


def build_members(rows, cols, args, ratios):
    strategy = args.strategy
    if strategy == "stratified":
        if not args.label_col:
            raise ValueError("--label-col is required for strategy=stratified")
        if args.label_col not in cols:
            raise ValueError(f"label column '{args.label_col}' not found")
        return split_stratified(rows, cols, args.label_col, ratios, args.seed)
    if strategy == "group":
        if not args.group_col:
            raise ValueError("--group-col is required for strategy=group")
        if args.group_col not in cols:
            raise ValueError(f"group column '{args.group_col}' not found")
        return split_group(rows, cols, args.group_col, ratios, args.seed)
    if strategy == "temporal":
        if not args.time_col:
            raise ValueError("--time-col is required for strategy=temporal")
        if args.time_col not in cols:
            raise ValueError(f"time column '{args.time_col}' not found")
        return split_temporal(rows, cols, args.time_col, ratios, args.seed)
    return split_random(rows, cols, ratios, args.seed)


def split(args):
    dataset_dir = os.path.join(args.repo_root, "artifacts", "datasets", args.dataset)
    if not os.path.isdir(dataset_dir):
        print(f"error: dataset not found: {dataset_dir}", file=sys.stderr)
        return 2
    try:
        ratios = parse_ratios(args.ratios)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.seed is None:
        print("error: --seed is required (splits must be reproducible)",
              file=sys.stderr)
        return 2

    rows, cols = load_frozen_rows(dataset_dir)
    if not rows:
        print(f"error: no rows under {dataset_dir}/data", file=sys.stderr)
        return 2

    keys = [row_key(r, cols) for r in rows]
    if len(set(keys)) != len(keys):
        print("error: duplicate rows share a content key — de-duplicate "
              "before splitting (a partition cannot be ambiguous)",
              file=sys.stderr)
        return 2

    try:
        members = build_members(rows, cols, args, ratios)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    total = sum(len(members[s]) for s in SPLITS)
    if total != len(rows) or len({k for s in SPLITS for k in members[s]}) != len(rows):
        print("error: split membership does not partition the dataset",
              file=sys.stderr)
        return 2
    empty = [s for s in SPLITS if not members[s]]
    if empty:
        print(f"error: empty partition(s) {empty} — dataset too small or "
              "ratios too skewed", file=sys.stderr)
        return 2

    sh = split_hash(members)
    manifest = {
        "schema": SPLIT_SCHEMA,
        "dataset": args.dataset,
        "strategy": args.strategy,
        "seed": args.seed,
        "label_col": args.label_col,
        "group_col": args.group_col,
        "time_col": args.time_col,
        "ratios": ratios,
        "counts": {s: len(members[s]) for s in SPLITS},
        "members": members,
        "split_sha256": sh,
    }
    with open(os.path.join(dataset_dir, "split.json"), "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")

    contract_path = os.path.join(dataset_dir, "CONTRACT.json")
    with open(contract_path) as f:
        contract = json.load(f)
    contract["splits"] = [{"strategy": args.strategy, "seed": args.seed,
                           "manifest": "split.json", "split_sha256": sh}]
    with open(contract_path, "w") as f:
        json.dump(contract, f, indent=2, sort_keys=True)
        f.write("\n")

    print(f"split {args.dataset}: strategy={args.strategy} seed={args.seed} "
          f"counts={manifest['counts']} split_sha256={sh}")
    return 0


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)

    fp = sub.add_parser("freeze")
    fp.add_argument("--source", required=True, help="source file or directory")
    fp.add_argument("--name", required=True, help="dataset name (lowercase-hyphenated)")
    fp.add_argument("--schema", help="schema JSON to record under audits/")
    fp.add_argument("--report", help="data_audit.py JSON report; blocks if it has blocks")
    fp.add_argument("--pii", action="store_true", help="declare PII present")
    fp.add_argument("--repo-root", default=".", help="repo root (default: cwd)")

    sp = sub.add_parser("split")
    sp.add_argument("--dataset", required=True, help="frozen content_sha256")
    sp.add_argument("--strategy", required=True,
                    choices=["stratified", "group", "temporal", "random"])
    sp.add_argument("--label-col", help="label column (stratified)")
    sp.add_argument("--group-col", help="group/entity column (group)")
    sp.add_argument("--time-col", help="time column (temporal)")
    sp.add_argument("--seed", type=int, help="RNG seed (required)")
    sp.add_argument("--ratios", default="0.8/0.1/0.1", help="train/val/test")
    sp.add_argument("--repo-root", default=".", help="repo root (default: cwd)")

    args = ap.parse_args()
    if args.action == "freeze":
        return freeze(args)
    return split(args)


if __name__ == "__main__":
    sys.exit(main())
