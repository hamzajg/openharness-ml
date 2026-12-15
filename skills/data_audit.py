#!/usr/bin/env python3
"""data_audit — dataset validation for the /data pipeline.

File mode (`--data <file>`):
  - schema: expected columns present; types, ranges and null rates enforced
    when the schema is typed; legacy `{col: "type"}` form still accepted
  - leakage: exact duplicates shared with a reference (train vs test split
    or prior version)
  - near-duplicates: shingled min-hash similarity (default Jaccard 0.9);
    near-dups across the boundary are blocking, within the file a warning
  - balance: class distribution for a label column
  - drift: numeric column distribution shift vs a reference file
  - pii: regex detectors (email, phone, national-id, credit-card/Luhn,
    IPv4); blocking only when PII is declared (`--pii`)

Frozen mode (`--dataset <content-sha>`):
  - integrity: re-hash the frozen files and the split membership against
    CONTRACT.json — a mutated or hand-edited dataset is caught
  - guarantees: re-derive the split's group/temporal exclusivity from
    split.json, independently of the splitter

Emits a JSON report (--out) and prints a summary. Exit 0 = clean or
warnings only; exit 1 = blocking findings; exit 2 = usage/IO errors.
--report-only downgrades blocking findings to warnings (exit 0).
"""

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import sys
from collections import Counter

# --------------------------------------------------------------------------
# dataset identity primitives (shared with skills/dataset.py)
# --------------------------------------------------------------------------

SPLITS = ("train", "val", "test")


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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


def split_hash(members, splits=SPLITS):
    """Canonical hash of a partition assignment (split name + sorted keys)."""
    h = hashlib.sha256()
    for name in splits:
        h.update(name.encode())
        h.update(b"\n")
        for k in sorted(members.get(name, [])):
            h.update(k.encode())
            h.update(b"\n")
    return h.hexdigest()


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------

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


def load_frozen_rows(dataset_dir):
    """Read every file under <dataset_dir>/data into (rows, sorted cols)."""
    data_dir = os.path.join(dataset_dir, "data")
    rows, cols = [], set()
    for root, dirs, names in os.walk(data_dir):
        dirs.sort()
        for n in sorted(names):
            r, c = load_rows(os.path.join(root, n))
            rows.extend(r)
            cols.update(c)
    return rows, sorted(cols)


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


# --------------------------------------------------------------------------
# typed schema
# --------------------------------------------------------------------------

def _is_int(s):
    return re.fullmatch(r"[+-]?\d+", s) is not None


def _is_float(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def _is_bool(s):
    return s in {"true", "false", "0", "1", "yes", "no", "t", "f"}


def _type_ok(kind, s):
    if kind == "int":
        return _is_int(s)
    if kind == "float":
        return _is_float(s)
    if kind == "bool":
        return _is_bool(s)
    return True  # str / category / unknown accept any non-null value


def check_schema(rows, cols, schema):
    """Return (findings, report). Typed specs block; presence stays a warn."""
    findings = []
    columns = schema.get("columns", {}) if isinstance(schema, dict) else {}
    missing = [c for c in columns if c not in cols]
    unexpected = [c for c in cols if columns and c not in columns]
    all_null = [c for c in cols
                if all(norm_value(r.get(c)) == "" for r in rows)]
    if missing:
        findings.append(("block", "schema", f"missing columns: {missing}"))
    if unexpected:
        findings.append(("warn", "schema", f"unexpected columns: {unexpected}"))
    if all_null:
        findings.append(("warn", "schema", f"all-null columns: {all_null}"))

    detail = {}
    n = len(rows)
    for col, spec in columns.items():
        if col not in cols:
            continue
        opt = {"type": spec} if isinstance(spec, str) else dict(spec or {})
        kind = opt.get("type")
        allowed = ({norm_value(a) for a in opt["allowed"]}
                   if "allowed" in opt else None)
        vtype = vrange = vallowed = nulls = 0
        for r in rows:
            s = norm_value(r.get(col))
            if s == "":
                nulls += 1
                continue
            if kind and not _type_ok(kind, s):
                vtype += 1
                continue
            if kind in ("int", "float") and ("min" in opt or "max" in opt):
                try:
                    x = float(s)
                except ValueError:
                    x = None
                if x is not None and (("min" in opt and x < opt["min"])
                                      or ("max" in opt and x > opt["max"])):
                    vrange += 1
            if allowed is not None and s not in allowed:
                vallowed += 1
        null_rate = nulls / n if n else 0.0
        if vtype:
            findings.append(("block", "schema",
                             f"column '{col}': {vtype} value(s) not type {kind}"))
        if vrange:
            findings.append(("block", "schema",
                             f"column '{col}': {vrange} value(s) out of range"))
        if vallowed:
            findings.append(("block", "schema",
                             f"column '{col}': {vallowed} value(s) not allowed"))
        if opt.get("nullable") is False and nulls:
            findings.append(("block", "schema",
                             f"column '{col}': {nulls} null(s) but nullable=false"))
        elif "max_null_rate" in opt and null_rate > opt["max_null_rate"]:
            findings.append(("block", "schema",
                             f"column '{col}': null rate {null_rate:.2f} exceeds "
                             f"{opt['max_null_rate']}"))
        detail[col] = {"nulls": nulls, "null_rate": round(null_rate, 4),
                       "type_violations": vtype, "range_violations": vrange,
                       "allowed_violations": vallowed}
    return findings, {"missing": missing, "unexpected": unexpected,
                      "all_null": all_null, "columns": detail}


# --------------------------------------------------------------------------
# near-duplicate similarity (shingled min-hash bands)
# --------------------------------------------------------------------------

_SHINGLE = 3
_PERMS = 64
_BANDS = 16
_BAND_ROWS = _PERMS // _BANDS
_MINHASH_SEED = 0x5EED
_MERSENNE = (1 << 61) - 1


def shingles(text, k=_SHINGLE):
    toks = re.findall(r"\w+", text.lower())
    if not toks:
        return frozenset()
    if len(toks) < k:
        return frozenset(toks)
    return frozenset(" ".join(toks[i:i + k]) for i in range(len(toks) - k + 1))


def _row_text(row, cols):
    return " ".join(norm_value(row.get(c)) for c in sorted(cols))


def _perm_coeffs(n, seed):
    rng = random.Random(seed)
    return [(rng.randrange(1, _MERSENNE), rng.randrange(0, _MERSENNE))
            for _ in range(n)]


def _minhash(token_ids, coeffs):
    return tuple(min((a * x + b) % _MERSENNE for x in token_ids)
                 for a, b in coeffs)


def _token_ids(shingle_set):
    return [int.from_bytes(hashlib.sha256(t.encode()).digest()[:8], "big")
            for t in shingle_set]


def _band_keys(sig):
    for bi in range(_BANDS):
        chunk = sig[bi * _BAND_ROWS:(bi + 1) * _BAND_ROWS]
        digest = hashlib.sha256(
            b"".join(x.to_bytes(8, "big") for x in chunk)).digest()
        yield bi, digest


def _candidate_pairs(items):
    buckets = {}
    for it in items:
        for band in _band_keys(it["sig"]):
            buckets.setdefault(band, []).append(it)
    seen, pairs = set(), []
    for members in buckets.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                ka = (a["side"], a["idx"])
                kb = (b["side"], b["idx"])
                if ka == kb:
                    continue
                key = (ka, kb) if ka < kb else (kb, ka)
                if key in seen:
                    continue
                seen.add(key)
                pairs.append((a, b) if ka < kb else (b, a))
    return pairs


def _jaccard(x, y):
    union = x | y
    return len(x & y) / len(union) if union else 0.0


def near_dup_counts(rows, cols, ref_rows, ref_cols, threshold):
    """Return (within_file_pairs, cross_boundary_pairs) at the threshold."""
    coeffs = _perm_coeffs(_PERMS, _MINHASH_SEED)
    items = []

    def add(row, rcols, side, idx):
        sh = shingles(_row_text(row, rcols))
        ids = _token_ids(sh)
        items.append({"side": side, "idx": idx, "sh": sh,
                      "sig": _minhash(ids, coeffs) if ids else None,
                      "rh": row_hash(row, rcols)})

    for i, r in enumerate(rows):
        add(r, cols, "A", i)
    for i, r in enumerate(ref_rows or []):
        add(r, ref_cols, "B", i)

    within = cross = 0
    for a, b in _candidate_pairs([it for it in items if it["sig"]]):
        if not a["sh"] or not b["sh"]:
            continue
        if _jaccard(a["sh"], b["sh"]) < threshold:
            continue
        if a["side"] == "B":  # both reference rows — not audited here
            continue
        if a["side"] != b["side"]:
            if a["rh"] == b["rh"]:  # exact dup — already reported as leakage
                continue
            cross += 1
        else:
            within += 1
    return within, cross


# --------------------------------------------------------------------------
# PII scan
# --------------------------------------------------------------------------

_PII = {
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    "ipv4": re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"),
    "credit_card": re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)"),
    "national_id": re.compile(r"(?<!\d)(?:\d{3}-\d{2}-\d{4}|\d{9,14})(?!\d)"),
    "phone": re.compile(r"(?<![\w.])(?:\+\d{1,3}[ \-.]?)?(?:\(\d{1,4}\)[ \-.]?)?"
                        r"\d{2,4}[ .\-]\d{2,4}[ .\-]?\d{0,4}(?!\d)"),
}


def _luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def pii_hits(value):
    s = str(value)
    hits = set()
    if _PII["email"].search(s):
        hits.add("email")
    for m in _PII["ipv4"].finditer(s):
        if all(int(o) <= 255 for o in m.group().split(".")):
            hits.add("ipv4")
    card = False
    for m in _PII["credit_card"].finditer(s):
        d = re.sub(r"\D", "", m.group())
        if 13 <= len(d) <= 19 and len(set(d)) > 1 and _luhn(d):
            hits.add("credit_card")
            card = True
    for m in _PII["national_id"].finditer(s):
        d = re.sub(r"\D", "", m.group())
        if 9 <= len(d) <= 14 and not card:
            hits.add("national_id")
    for m in _PII["phone"].finditer(s):
        if len(re.sub(r"\D", "", m.group())) >= 9:
            hits.add("phone")
    return hits


def pii_scan(rows, cols):
    per_col, totals = {}, Counter()
    for c in cols:
        counts = Counter()
        for r in rows:
            for det in pii_hits(r.get(c)):
                counts[det] += 1
                totals[det] += 1
        if counts:
            per_col[c] = dict(counts)
    return per_col, dict(totals)


# --------------------------------------------------------------------------
# content checks (file mode and frozen mode)
# --------------------------------------------------------------------------

def _content_checks(rows, cols, args, findings, report):
    schema = {}
    if args.schema:
        with open(args.schema) as f:
            schema = json.load(f)
    sfind, sreport = check_schema(rows, cols, schema)
    findings.extend(sfind)
    report["checks"]["schema"] = sreport

    if args.label_col:
        if args.label_col not in cols:
            findings.append(("block", "label",
                             f"label column '{args.label_col}' not found"))
        else:
            counts = Counter(norm_value(r.get(args.label_col)) for r in rows)
            total = sum(counts.values())
            dist = {k: round(v / total, 4) for k, v in counts.most_common()}
            minority = min(counts.values()) / total if counts else 0
            sev = "block" if minority < 0.01 else ("warn" if minority < 0.05 else "info")
            findings.append((sev, "balance",
                             f"label '{args.label_col}': {len(counts)} classes, "
                             f"minority share {minority:.4f}"))
            report["checks"]["balance"] = {"classes": len(counts),
                                           "distribution": dist}

    ref_rows = ref_cols = None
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

    th = args.near_dup_threshold
    within, cross = near_dup_counts(rows, cols, ref_rows, ref_cols, th)
    if cross:
        findings.append(("block", "near_dup",
                         f"{cross} near-duplicate pair(s) across the boundary "
                         f"(Jaccard>={th})"))
    if within:
        findings.append(("warn", "near_dup",
                         f"{within} near-duplicate pair(s) within the file"))
    report["checks"]["near_dup"] = {"threshold": th, "within": within,
                                    "cross": cross}

    per_col, totals = pii_scan(rows, cols)
    cols_found = sorted(per_col)
    if totals:
        sev = "block" if args.pii else "warn"
        findings.append((sev, "pii",
                         f"PII detected in column(s) {cols_found}: {totals}"))
    report["checks"]["pii"] = {"declared": bool(args.pii), "columns": cols_found,
                               "totals": totals}


# --------------------------------------------------------------------------
# frozen-dataset integrity and split guarantees
# --------------------------------------------------------------------------

def _time_key(s):
    try:
        return (0, float(s), "")
    except ValueError:
        return (1, 0.0, s)


def _split_guarantees(rows, cols, manifest, members):
    findings = []
    keys = [row_hash(r, cols) for r in rows]
    key2split = {k: s for s in SPLITS for k in members.get(s, [])}
    total = sum(len(members.get(s, [])) for s in SPLITS)
    if (total != len(rows) or len(set(keys)) != total
            or any(k not in key2split for k in keys)):
        findings.append(("block", "split",
                         "split membership does not partition the frozen rows"))

    strategy = manifest.get("strategy")
    if strategy == "group" and manifest.get("group_col"):
        gc = manifest["group_col"]
        if gc not in cols:
            findings.append(("block", "split", f"group column '{gc}' not in data"))
        else:
            seen, leak = {}, set()
            for r in rows:
                k = row_hash(r, cols)
                if k not in key2split:
                    continue
                g = norm_value(r.get(gc))
                if g in seen and seen[g] != key2split[k]:
                    leak.add(g)
                seen.setdefault(g, key2split[k])
            if leak:
                findings.append(("block", "split",
                                 f"group leakage: {sorted(leak)[:5]} span "
                                 "multiple splits"))

    if strategy == "temporal" and manifest.get("time_col"):
        tc = manifest["time_col"]
        if tc not in cols:
            findings.append(("block", "split", f"time column '{tc}' not in data"))
        else:
            tset = {s: set(members.get(s, [])) for s in SPLITS}
            buckets = {s: [] for s in SPLITS}
            for r in rows:
                k = row_hash(r, cols)
                for s in SPLITS:
                    if k in tset[s]:
                        buckets[s].append(_time_key(norm_value(r.get(tc))))
                        break
            tr, va, te = buckets["train"], buckets["val"], buckets["test"]
            if tr and va and max(tr) > min(va):
                findings.append(("block", "split", "temporal leakage: train past val"))
            if va and te and max(va) > min(te):
                findings.append(("block", "split", "temporal leakage: val past test"))
            if tr and te and max(tr) > min(te):
                findings.append(("block", "split", "temporal leakage: train past test"))
    return findings


def _dataset_checks(args):
    base = os.path.join(args.repo_root or ".", "artifacts", "datasets", args.dataset)
    contract_path = os.path.join(base, "CONTRACT.json")
    if not os.path.isfile(contract_path):
        print(f"error: CONTRACT.json not found: {contract_path}", file=sys.stderr)
        return None, None

    with open(contract_path) as f:
        contract = json.load(f)
    findings = []
    rows, cols = load_frozen_rows(base)
    report = {"dataset": args.dataset, "rows": len(rows), "cols": cols,
              "checks": {}}

    entries, mismatched = [], []
    for fm in contract.get("files", []):
        p = fm.get("path", "")
        fp = os.path.join(base, p)
        rel = p[len("data/"):] if p.startswith("data/") else p
        if not os.path.isfile(fp):
            mismatched.append(p)
            continue
        sha = file_sha256(fp)
        if fm.get("sha256") and sha != fm["sha256"]:
            mismatched.append(p)
        entries.append((rel, sha))
    recomputed = content_hash(entries) if entries else None
    if mismatched:
        findings.append(("block", "integrity",
                         f"frozen file(s) modified or missing: {mismatched}"))
    if recomputed != contract.get("content_sha256"):
        findings.append(("block", "integrity",
                         f"content_sha256 mismatch: contract="
                         f"{contract.get('content_sha256')} recomputed={recomputed}"))
    report["checks"]["integrity"] = {"content_sha256": contract.get("content_sha256"),
                                     "recomputed": recomputed,
                                     "mismatched": mismatched}

    split_path = os.path.join(base, "split.json")
    if os.path.isfile(split_path):
        with open(split_path) as f:
            manifest = json.load(f)
        members = manifest.get("members", {})
        sh = split_hash(members)
        if sh != manifest.get("split_sha256"):
            findings.append(("block", "split",
                             "split_sha256 mismatch — membership was edited"))
        recorded = {s.get("split_sha256") for s in contract.get("splits", [])}
        if manifest.get("split_sha256") not in recorded:
            findings.append(("warn", "split",
                             "split manifest not recorded in CONTRACT.json"))
        findings += _split_guarantees(rows, cols, manifest, members)
        report["checks"]["split"] = {"strategy": manifest.get("strategy"),
                                     "counts": manifest.get("counts"),
                                     "split_sha256": manifest.get("split_sha256"),
                                     "recomputed": sh}
    else:
        findings.append(("warn", "split",
                         "no split.json — dataset is unpartitioned"))

    _content_checks(rows, cols, args, findings, report)
    return findings, report


def audit(args):
    """Return (findings, report); (None, None) signals an IO/usage error."""
    if args.dataset:
        return _dataset_checks(args)
    rows, cols = load_rows(args.data, limit=args.limit)
    report = {"rows": len(rows), "cols": cols, "checks": {}}
    findings = []
    if not rows:
        findings.append(("block", "empty", "dataset has no rows"))
        return findings, report
    _content_checks(rows, cols, args, findings, report)
    return findings, report


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="dataset file (.csv or .jsonl)")
    src.add_argument("--dataset", help="frozen dataset content_sha256 (audit "
                    "artifacts/datasets/<sha>/)")
    ap.add_argument("--repo-root", default=".", help="repo root for --dataset")
    ap.add_argument("--schema", help='JSON schema: {"columns": {col: type|spec}}')
    ap.add_argument("--label-col", help="label column for balance check")
    ap.add_argument("--reference", help="reference dataset for leakage/drift checks")
    ap.add_argument("--near-dup-threshold", type=float, default=0.9,
                    help="Jaccard threshold for near-duplicate pairs (default 0.9)")
    ap.add_argument("--pii", action="store_true",
                    help="declare PII must be redacted; unredacted matches block")
    ap.add_argument("--limit", type=int, default=None, help="max rows to read")
    ap.add_argument("--out", help="write JSON report to path")
    ap.add_argument("--report-only", action="store_true",
                    help="never exit nonzero on findings")
    args = ap.parse_args()

    if args.data and not os.path.isfile(args.data):
        print(f"error: data file not found: {args.data}", file=sys.stderr)
        return 2
    if args.reference and not os.path.isfile(args.reference):
        print(f"error: reference file not found: {args.reference}", file=sys.stderr)
        return 2
    if args.schema and not os.path.isfile(args.schema):
        print(f"error: schema file not found: {args.schema}", file=sys.stderr)
        return 2

    findings, report = audit(args)
    if report is None:
        return 2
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
        print(f"[{sev.upper():5}] {check:9} {detail}")
    print(f"rows={report['rows']} cols={len(report['cols'])} "
          f"block={report['summary']['block']} warn={report['summary']['warn']}")

    if report["summary"]["block"] and not args.report_only:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
