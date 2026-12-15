#!/usr/bin/env python3
"""evaluate — turn runs into a rigorous, checked evaluation.json (ADR 0002).

Compares a candidate run group against a named baseline group over their
shared metrics and writes `experiments/<exp>/evaluation.json` (schema
`openharness.evaluation/1`, see `SELF/blocks/evaluation-contract.md`):

  - point estimate + confidence interval (t-based) per side
  - effect size (Cohen's d) between the groups
  - Welch t-test p-value with the Welch–Satterthwaite df, then a
    Holm–Bonferroni correction across all metrics compared
  - a verdict per metric: improved | regressed | within-noise |
    incomparable | undetermined

One run per side has no interval: it is reported UNDETERMINED, never a bare
number. Two runs whose dataset content+split hashes differ are INCOMPARABLE
(compare.py signature) and are not compared.

Stdlib only, deterministic, no network.

Usage:
  evaluate.py --exp <name> --baseline <run-id[,run-id…]>
              --candidate <run-id[,run-id…]> [--metric <key>]
              [--split test] [--alpha 0.05] [--out <path>] [--repo-root .]
  evaluate.py --export <track.json> --baseline <ids> --candidate <ids> \\
              --exp <name> [--out <path>]

Exit 0 on success; 2 on usage/data error (e.g. no shared metric).
"""

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from statistics import mean, stdev

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare  # noqa: E402

SCHEMA = "openharness.evaluation/1"


# ---------- Student's t (stdlib; no scipy) ----------

def _betacf(a, b, x):
    MAXIT, EPS, FPMIN = 200, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < EPS:
            break
    return h


def _betai(a, b, x):
    """Regularized incomplete beta I_x(a,b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_sf(t, df):
    """Two-sided tail P(|T| > |t|) for a t-distribution with df."""
    if df <= 0:
        return 1.0
    x = df / (df + t * t)
    return _betai(df / 2.0, 0.5, x)


def t_crit(df, alpha):
    """Two-sided critical value: t such that P(|T| > t) = alpha (bisection)."""
    lo, hi = 0.0, 1.0
    while t_sf(hi, df) > alpha and hi < 1e6:
        hi *= 2.0
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if t_sf(mid, df) > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------- statistics ----------

def group_stats(values, alpha):
    """mean + t-based CI. n<2 -> no interval (ci=None)."""
    n = len(values)
    m = mean(values)
    ci = None
    if n >= 2:
        half = t_crit(n - 1, alpha) * stdev(values) / math.sqrt(n)
        ci = [m - half, m + half]
    return {"mean": m, "ci": ci, "n": n}


def cohens_d(base, cand):
    """Pooled-SD effect size (cand - base); None when undefined."""
    na, nb = len(base), len(cand)
    if na < 2 or nb < 2:
        return None
    va, vb = stdev(base) ** 2, stdev(cand) ** 2
    sp2 = ((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)
    if sp2 <= 0:
        return 0.0 if mean(base) == mean(cand) else None
    return (mean(cand) - mean(base)) / math.sqrt(sp2)


def welch(base, cand):
    """Welch t-test with Welch–Satterthwaite df. Returns (t, p, df)."""
    na, nb = len(base), len(cand)
    if na < 2 or nb < 2:
        return None, None, None
    va, vb = stdev(base) ** 2, stdev(cand) ** 2
    se2 = va / na + vb / nb
    if se2 <= 0:
        return (0.0, 1.0, na + nb - 2) if mean(base) == mean(cand) else (math.inf, 0.0, 0.0)
    t = (mean(cand) - mean(base)) / math.sqrt(se2)
    df = se2 ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    return t, t_sf(abs(t), df), df


def holm(pvals):
    """Holm–Bonferroni adjusted p-values, order preserved."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvals[idx]))
        adj[idx] = running
    return adj


def verdict_for(delta, p_adj, alpha, higher_better, n_base, n_cand):
    if n_base < 2 or n_cand < 2:
        return "undetermined"
    favourable = delta > 0 if higher_better else delta < 0
    if p_adj is not None and p_adj < alpha:
        return "improved" if favourable else "regressed"
    return "within-noise"


# ---------- inputs ----------

def dataset_identity(run_dir):
    """First dataset ref's (content, split) hash from provenance, or None."""
    prov = compare.read_json(os.path.join(run_dir, "provenance.json"))
    refs = (prov.get("data") or {}).get("dataset_refs") or []
    for r in refs:
        if isinstance(r, dict) and r.get("sha256"):
            return {"content_sha256": r["sha256"], "split_sha256": r.get("split_sha256")}
    return None


def split_ids(s):
    return [x.strip() for x in s.split(",") if x.strip()]


def build(args):
    repo_root = os.path.abspath(args.repo_root)
    base_ids = split_ids(args.baseline)
    cand_ids = split_ids(args.candidate)
    wanted = base_ids + cand_ids

    exp_name, per_run = compare.collect_samples(repo_root, args.exp, args.export, wanted)
    missing = [i for i in wanted if i not in per_run]
    if missing:
        print(f"error: run(s) not found: {', '.join(missing)}", file=sys.stderr)
        return None

    def metrics_of(ids):
        return [per_run[i]["metrics"] for i in ids]

    base_runs, cand_runs = metrics_of(base_ids), metrics_of(cand_ids)

    # comparability (content + split hash must match)
    base_sigs = {per_run[i].get("dataset") for i in base_ids} - {None}
    cand_sigs = {per_run[i].get("dataset") for i in cand_ids} - {None}
    incomparable = (len(base_sigs) == 1 and len(cand_sigs) == 1
                    and next(iter(base_sigs)) != next(iter(cand_sigs)))

    shared = [k for k in sorted({k for r in base_runs for k in r})
              if all(k in r for r in cand_runs) and all(k in r for r in base_runs)]
    if args.metric:
        shared = [k for k in shared if k == args.metric]
    if not shared:
        print("error: no metric present in both baseline and candidate runs",
              file=sys.stderr)
        return None

    comparisons = []
    raw_p = []
    for key in shared:
        bvals = [r[key] for r in base_runs]
        cvals = [r[key] for r in cand_runs]
        bs = group_stats(bvals, args.alpha)
        cs = group_stats(cvals, args.alpha)
        delta = cs["mean"] - bs["mean"]
        comp = {
            "metric": key,
            "split": args.split,
            "baseline": bs,
            "candidate": cs,
            "delta": delta,
            "effect_size": cohens_d(bvals, cvals),
            "p_value": None,
            "p_adjusted": None,
            "significant": None,
            "verdict": "incomparable" if incomparable else "undetermined",
        }
        if not incomparable:
            _, p, _ = welch(bvals, cvals)
            comp["p_value"] = p
            raw_p.append(p)
        else:
            raw_p.append(None)
        comparisons.append(comp)

    # Holm correction across the (non-incomparable) comparisons
    present = [i for i, c in enumerate(comparisons) if c["p_value"] is not None]
    if present:
        adj = holm([comparisons[i]["p_value"] for i in present])
        for pos, i in enumerate(present):
            comparisons[i]["p_adjusted"] = adj[pos]

    for key, c in zip(shared, comparisons):
        if c["verdict"] != "incomparable":
            c["significant"] = (c["p_adjusted"] is not None
                                and c["p_adjusted"] < args.alpha)
            c["verdict"] = verdict_for(
                c["delta"], c["p_adjusted"], args.alpha,
                compare.higher_is_better(key),
                c["baseline"]["n"], c["candidate"]["n"])

    doc = {
        "schema": SCHEMA,
        "experiment": exp_name,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "split": args.split,
        "dataset": dataset_identity(per_run[base_ids[0]]["dir"])
        if per_run[base_ids[0]].get("dir") else None,
        "baseline": base_ids,
        "candidates": cand_ids,
        "correction": "holm",
        "alpha": args.alpha,
        "comparisons": comparisons,
    }
    return doc


def write_json(path, doc):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def summarize(doc):
    print(f"experiment: {doc['experiment']}  split: {doc['split']}  "
          f"correction: {doc['correction']}  alpha: {doc['alpha']}")
    print(f"baseline:   {','.join(doc['baseline'])}  candidate: {','.join(doc['candidates'])}")
    print(f"{'metric':<28} {'baseline':>12} {'candidate':>12} {'delta':>10} "
          f"{'p_adj':>8}  verdict")
    for c in doc["comparisons"]:
        p = "—" if c["p_adjusted"] is None else f"{c['p_adjusted']:.3g}"
        print(f"{c['metric']:<28} {c['baseline']['mean']:>12.4g} "
              f"{c['candidate']['mean']:>12.4g} {c['delta']:>+10.3g} "
              f"{p:>8}  {c['verdict']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", help="experiment name")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--export", help="track.py export JSON instead of run dirs")
    ap.add_argument("--baseline", required=True, help="baseline run-id[,run-id…]")
    ap.add_argument("--candidate", required=True, help="candidate run-id[,run-id…]")
    ap.add_argument("--metric", default=None, help="restrict to one metric key")
    ap.add_argument("--split", default="test", help="held-out split judged (default: test)")
    ap.add_argument("--alpha", type=float, default=0.05, help="significance level (default 0.05)")
    ap.add_argument("--out", default=None, help="output path (default experiments/<exp>/evaluation.json)")
    args = ap.parse_args()

    if not args.exp and not args.export:
        ap.error("--exp or --export required")

    doc = build(args)
    if doc is None:
        return 2

    out = args.out
    if not out:
        exp_name = args.exp or doc["experiment"]
        out = os.path.join(os.path.abspath(args.repo_root),
                           "experiments", exp_name, "evaluation.json")
    write_json(out, doc)
    summarize(doc)
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
