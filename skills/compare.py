#!/usr/bin/env python3
"""compare — metric tables, significance, and regression checks across runs.

Reads run directories (each with metrics.json) or a track.py export, and
compares candidate runs against a named baseline run.

Usage:
  compare.py --exp <name> --baseline <run-id> [--candidate <run-id> ...]
             [--metric <key>] [--repo-root .]
  compare.py --export <file.json> --baseline <run-id> [--candidate ...]

For each shared metric it reports baseline vs candidate deltas. Run-ids may
be comma-separated groups (e.g. --baseline s1,s2,s3 --candidate t1,t2,t3)
to compare multi-seed replicates; group columns show means. With ≥2 runs per
side, a Welch t-test (stdlib) reports significance; with a single sample per
side, significance is UNDETERMINED. Exit 0 always for successful comparison;
exit 2 on usage errors. Regressions (candidate worse than baseline beyond
--tolerance, default 0) are flagged REGRESSION.
"""

import argparse
import json
import math
import os
import sys
from statistics import mean, stdev


def load_run_metrics(run_dir):
    path = os.path.join(run_dir, "metrics.json")
    try:
        with open(path) as f:
            m = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"warning: cannot read {path}: {e}", file=sys.stderr)
        return {}
    return {k: v for k, v in m.items()
            if not k.startswith("_") and isinstance(v, (int, float)) and not isinstance(v, bool)}


def find_run_dir(repo_root, exp, run_id):
    d = os.path.join(repo_root, "experiments", exp, "runs", run_id)
    return d if os.path.isdir(d) else None


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def dataset_signature(run_dir):
    """Sorted (content_sha256, split_sha256) pairs from provenance.json, or None.

    Two runs are comparable only if they share *both* the dataset content
    hash and the split hash (data-contract.md §Two hashes): the same data
    partitioned differently is not a valid comparison. An absent/empty
    signature is treated as unknown.
    """
    prov = read_json(os.path.join(run_dir, "provenance.json"))
    refs = (prov.get("data") or {}).get("dataset_refs") or []
    parts = []
    for r in refs:
        if not isinstance(r, dict) or not r.get("sha256"):
            continue
        parts.append(f"{r['sha256']}:{r.get('split_sha256') or ''}")
    parts.sort()
    return ",".join(parts) if parts else None


def welch_ttest(a, b):
    """Two-sided Welch t-test, stdlib only. Returns (t, approx_p_via_normal)."""
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return None, None
    ma, mb = mean(a), mean(b)
    va, vb = stdev(a) ** 2, stdev(b) ** 2
    se = math.sqrt(va / na + vb / nb)
    if se == 0:
        return (0.0, 1.0) if ma == mb else (float("inf"), 0.0)
    t = (ma - mb) / se
    # normal approximation for p (fine for smoke-level reporting)
    p = math.erfc(abs(t) / math.sqrt(2))
    return t, p


def collect_samples(repo_root, exp, export, run_ids):
    """Return {metric: {run_id: value}} plus per-run metric dicts."""
    per_run = {}
    if export:
        with open(export) as f:
            data = json.load(f)
        exp_name = data.get("experiment", exp or "?")
        for r in data.get("runs", []):
            rid = r["run_id"]
            per_run[rid] = {"dir": r.get("run_dir"),
                            "metrics": {k: v for k, v in (r.get("metrics") or {}).items()
                                        if isinstance(v, (int, float))}}
        return exp_name, per_run
    exp_name = exp
    for rid in run_ids:
        rd = find_run_dir(repo_root, exp_name, rid)
        if not rd:
            print(f"error: run not found: experiments/{exp_name}/runs/{rid}", file=sys.stderr)
            sys.exit(2)
        per_run[rid] = {"dir": rd, "metrics": load_run_metrics(rd),
                        "dataset": dataset_signature(rd)}
    return exp_name, per_run


def higher_is_better(metric_key):
    bad = ("loss", "error", "latency", "perplexity", "ece", "brier")
    k = metric_key.lower()
    return not any(b in k for b in bad)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", help="experiment name")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--export", help="track.py export JSON instead of run dirs")
    ap.add_argument("--baseline", required=True, help="baseline run-id")
    ap.add_argument("--candidate", action="append", default=[],
                    help="candidate run-id (repeatable; default: all non-baseline)")
    ap.add_argument("--metric", default=None, help="restrict to one metric key")
    ap.add_argument("--tolerance", type=float, default=0.0,
                    help="allowed regression magnitude before flagging (default 0)")
    args = ap.parse_args()

    if not args.exp and not args.export:
        ap.error("--exp or --export required")

    repo_root = os.path.abspath(args.repo_root)

    def split_ids(s):
        return [x.strip() for x in s.split(",") if x.strip()]

    baseline_ids = split_ids(args.baseline)
    cand_groups = [split_ids(c) for c in args.candidate]

    baseline_is_file = len(baseline_ids) == 1 and (
        baseline_ids[0].endswith(".json") or os.path.isfile(baseline_ids[0]))

    per_run = {}   # run_id -> metrics dict
    dataset_sigs = {}  # run_id -> dataset signature (for comparability checks)
    exp_name = args.exp

    if baseline_is_file:
        # baseline is a standalone metrics.json (e.g. baselines/<name>/metrics.json)
        bpath = baseline_ids[0]
        if not os.path.isabs(bpath):
            bpath = os.path.join(repo_root, bpath)
        try:
            with open(bpath) as f:
                bmetrics = {k: v for k, v in json.load(f).items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool)}
        except (OSError, json.JSONDecodeError) as e:
            print(f"error: cannot read baseline metrics {bpath}: {e}", file=sys.stderr)
            return 2
        exp_name = exp_name or os.path.basename(os.path.dirname(bpath))
        per_run["<baseline-file>"] = bmetrics
        baseline_ids = ["<baseline-file>"]
    else:
        wanted = baseline_ids + [i for g in cand_groups for i in g]
        exp_name, collected = collect_samples(repo_root, exp_name, args.export, wanted)
        per_run = {rid: v["metrics"] for rid, v in collected.items()}
        dataset_sigs = {rid: v.get("dataset") for rid, v in collected.items()}

    missing = [i for i in baseline_ids if i not in per_run]
    if missing:
        print(f"error: baseline run not found: {', '.join(missing)}", file=sys.stderr)
        return 2

    # default candidates: all collected non-baseline runs, one group each
    if not cand_groups:
        cand_groups = [[r] for r in per_run if r not in baseline_ids]
    # validate candidate ids
    for g in cand_groups:
        for i in g:
            if i not in per_run:
                rd = find_run_dir(repo_root, exp_name, i)
                if not rd:
                    print(f"error: run not found: experiments/{exp_name}/runs/{i}",
                          file=sys.stderr)
                    return 2
                per_run[i] = load_run_metrics(rd)
                dataset_sigs[i] = dataset_signature(rd)

    base_runs = [per_run[i] for i in baseline_ids]

    def group_mean(runs, key):
        vals = [r[key] for r in runs if isinstance(r.get(key), (int, float))
                and not isinstance(r.get(key), bool)]
        return mean(vals) if vals else None

    all_keys = [args.metric] if args.metric else sorted(
        {k for r in list(per_run.values()) for k in r})

    cand_labels = [",".join(g) if len(g) > 1 else g[0] for g in cand_groups]

    # Comparability: a fair comparison needs a shared dataset hash
    # (evidence-bundle.md). Flag candidate groups whose dataset differs.
    base_sigs = {dataset_sigs.get(i) for i in baseline_ids} - {None}
    incomparable = []
    for g, label in zip(cand_groups, cand_labels):
        cand_sigs = {dataset_sigs.get(i) for i in g} - {None}
        if len(base_sigs) == 1 and len(cand_sigs) == 1 and \
                next(iter(cand_sigs)) != next(iter(base_sigs)):
            incomparable.append(label)

    regressions = []
    print(f"experiment: {exp_name}")
    print(f"baseline:   {','.join(baseline_ids)}"
          + (f"  (n={len(base_runs)})" if len(base_runs) > 1 else ""))
    print(f"{'metric':<28} {'baseline':>12} "
          + "".join(f"{c[:12]:>14}" for c in cand_labels) + "  verdict")
    sig_notes = []
    for key in all_keys:
        bv = group_mean(base_runs, key)
        if bv is None:
            continue
        row = f"{key:<28} {bv:>12.4g} "
        deltas = []
        for g, label in zip(cand_groups, cand_labels):
            cruns = [per_run[i] for i in g]
            cv = group_mean(cruns, key)
            if cv is None:
                row += f"{'—':>14}"
                continue
            delta = cv - bv
            deltas.append((label, cv, delta, len(cruns)))
            row += f"{cv:>12.4g}({('+' if delta >= 0 else '')}{delta:.3g})"[:14].rjust(14)
            # significance vs baseline group
            bvals = [r[key] for r in base_runs
                     if isinstance(r.get(key), (int, float))
                     and not isinstance(r.get(key), bool)]
            cvals = [r[key] for r in cruns
                     if isinstance(r.get(key), (int, float))
                     and not isinstance(r.get(key), bool)]
            if len(bvals) >= 2 and len(cvals) >= 2:
                t, p = welch_ttest(bvals, cvals)
                sig = f"p={p:.3g}" if p is not None else "p=?"
            else:
                sig = "UNDETERMINED"
            sig_notes.append((key, label, sig))
        worse = []
        for label, cv, delta, _n in deltas:
            improved = delta > 0 if higher_is_better(key) else delta < 0
            if not improved and abs(delta) > args.tolerance:
                worse.append(label)
        verdict = "REGRESSION:" + ",".join(worse) if worse else ("ok" if deltas else "no-candidates")
        if worse:
            regressions.append((key, worse))
        print(row + f"  {verdict}")

    print()
    if sig_notes:
        print("significance (Welch t-test, two-sided, normal approx):")
        for key, label, sig in sig_notes:
            print(f"  {key:<28} {label:<20} {sig}")
        print()
    if incomparable:
        print("INCOMPARABLE:")
        for label in incomparable:
            print(f"  {label}: dataset content or split hash differs from baseline — "
                  f"not a valid comparison (data-contract.md)")
        print()
    if regressions:
        print("REGRESSIONS:")
        for key, ws in regressions:
            print(f"  {key}: {', '.join(ws)}")
        return 1
    print("no regressions beyond tolerance")
    return 0


if __name__ == "__main__":
    sys.exit(main())
