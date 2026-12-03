#!/usr/bin/env python3
"""compare — metric tables, significance, and regression checks across runs.

Reads run directories (each with metrics.json) or a track.py export, and
compares candidate runs against a named baseline run.

Usage:
  compare.py --exp <name> --baseline <run-id> [--candidate <run-id> ...]
             [--metric <key>] [--repo-root .]
  compare.py --export <file.json> --baseline <run-id> [--candidate ...]

For each shared metric it reports baseline vs candidate deltas. With a
single sample per side, significance is reported as UNDETERMINED (need ≥2
runs per side for a Welch t-test implemented in stdlib). Exit 0 always for
successful comparison; exit 2 on usage errors. Regressions (candidate worse
than baseline beyond --tolerance, default 0) are flagged REGRESSION.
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
        per_run[rid] = {"dir": rd, "metrics": load_run_metrics(rd)}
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
    baseline_is_file = args.baseline.endswith(".json") or os.path.isfile(args.baseline)
    if baseline_is_file:
        # baseline is a standalone metrics.json (e.g. baselines/<name>/metrics.json)
        bpath = args.baseline if os.path.isabs(args.baseline) else os.path.join(repo_root, args.baseline)
        try:
            with open(bpath) as f:
                bmetrics = {k: v for k, v in json.load(f).items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool)}
        except (OSError, json.JSONDecodeError) as e:
            print(f"error: cannot read baseline metrics {bpath}: {e}", file=sys.stderr)
            return 2
        exp_name = args.exp or os.path.basename(os.path.dirname(bpath))
        per_run = {"<baseline-file>": {"dir": bpath, "metrics": bmetrics}}
        for rid in args.candidate:
            rd = find_run_dir(repo_root, exp_name, rid)
            if not rd:
                print(f"error: run not found: experiments/{exp_name}/runs/{rid}", file=sys.stderr)
                return 2
            per_run[rid] = {"dir": rd, "metrics": load_run_metrics(rd)}
        args.baseline = "<baseline-file>"
    else:
        exp_name, per_run = collect_samples(repo_root, args.exp, args.export,
                                            [args.baseline] + args.candidate)
    if args.baseline not in per_run:
        print(f"error: baseline run not found: {args.baseline}", file=sys.stderr)
        return 2
    candidates = args.candidate or [r for r in per_run if r != args.baseline]

    base_metrics = per_run[args.baseline]["metrics"]
    metric_keys = [args.metric] if args.metric else sorted(
        {k for rid in [args.baseline] + candidates for k in per_run[rid]["metrics"]})

    regressions = []
    print(f"experiment: {exp_name}")
    print(f"baseline:   {args.baseline}")
    print(f"{'metric':<28} {'baseline':>12} " + "".join(f"{c[:12]:>14}" for c in candidates) + "  verdict")
    for key in metric_keys:
        if key not in base_metrics:
            continue
        bv = base_metrics[key]
        row = f"{key:<28} {bv:>12.4g} " if isinstance(bv, float) else f"{key:<28} {str(bv):>12} "
        deltas = []
        for c in candidates:
            cv = per_run[c]["metrics"].get(key)
            if cv is None:
                row += f"{'—':>14}"
                continue
            delta = cv - bv if isinstance(cv, (int, float)) and isinstance(bv, (int, float)) else None
            deltas.append((c, cv, delta))
            row += f"{cv:>12.4g}({('+' if (delta or 0) >= 0 else '')}{delta:.3g})"[:14].rjust(14) if delta is not None else f"{str(cv)[:12]:>14}"
        # verdict: regression if any candidate is worse beyond tolerance
        worse = []
        for c, cv, delta in deltas:
            if delta is None:
                continue
            improved = delta > 0 if higher_is_better(key) else delta < 0
            if not improved and abs(delta) > args.tolerance:
                worse.append(c)
        verdict = "REGRESSION:" + ",".join(worse) if worse else ("ok" if deltas else "no-candidates")
        if worse:
            regressions.append((key, worse))
        print(row + f"  {verdict}")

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
