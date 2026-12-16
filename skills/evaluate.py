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

When `--slices <field>` names a column in the run's predictions artifact
(kind: predictions in manifest.json, artifact-contract.md), per-slice
metrics, a bootstrap confidence interval on each slice's delta, a
worst-group guarantee judged against a floor declared in EXP.md
`## Robustness`, and the max slice gap vs baseline are recorded
(robustness-contract.md). A group below --bootstrap-min-samples is
`undetermined`, never silently called. When a predictions artifact carries
per-sample probabilities, ECE / Brier / reliability bins are recorded.
Absent an artifact, those sections are `{"not_applicable": "<reason>"}` — a
recorded fact, never a silent gap (evaluation-contract.md).

With `--shift-reference <cohort-id>` and `--shift-features a,b` (or the
`## Robustness` plan in EXP.md), each declared covariate's PSI against the
reference cohort (artifacts/cohorts/<id>/cohort.json) is recorded in a
`shift` block — `shifted` beyond `--shift-threshold` (default 0.25). A
signature mismatch with the reference is INCOMPARABLE, and an absent
reference is `{"not_applicable": "<reason>"}` (robustness-contract.md).

Stdlib only, deterministic, no network.

Usage:
  evaluate.py --exp <name> --baseline <run-id[,run-id…]>
              --candidate <run-id[,run-id…]> [--metric <key>]
              [--slices <field>] [--split test] [--alpha 0.05]
              [--bootstrap 1000] [--bootstrap-min-samples 20]
              [--out <path>] [--repo-root .]
  evaluate.py --export <track.json> --baseline <ids> --candidate <ids> \\
              --exp <name> [--out <path>]
  evaluate.py --check --exp <name> [--repo-root .]

`--check` validates experiments/<name>/EVALUATION.md against the contract:
the required sections are present, every metric / run-id / EXP.md success
criterion in evaluation.json appears in the prose, and — when EXP.md
declares a `## Robustness` plan — a worst-group line and a shift line are
stated. Exit 0 compliant, 1 on violation. Otherwise exit 0 on success; 2 on
usage/data error.
"""

import argparse
import bisect
import json
import math
import os
import random
import re
import sys
import zlib
from collections import Counter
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


def bootstrap_delta_ci(base, cand, n_boot, alpha, seed):
    """Percentile bootstrap CI on mean(cand) - mean(base) (ADR 0004 §1).

    Resamples the held-out per-sample values (many rows), never the seed
    count (few). `seed` makes a re-run reproduce the interval exactly.
    """
    rng = random.Random(seed)
    nb, nc = len(base), len(cand)
    deltas = []
    for _ in range(n_boot):
        bs = sum(base[rng.randrange(nb)] for _ in range(nb)) / nb
        cs = sum(cand[rng.randrange(nc)] for _ in range(nc)) / nc
        deltas.append(cs - bs)
    deltas.sort()
    lo = deltas[max(0, int((alpha / 2.0) * n_boot))]
    hi = deltas[min(n_boot - 1, int((1.0 - alpha / 2.0) * n_boot) - 1)]
    return [lo, hi]


def _dir_bounds(ci, higher_better):
    """Direction-of-interest bounds (positive = good) from a raw-delta CI."""
    lo, hi = ci
    return (lo, hi) if higher_better else (-hi, -lo)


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


def selection_block(expd):
    """The selection.json record this evaluation rests on, or None."""
    sel = compare.read_json(os.path.join(expd, "selection.json"))
    if not isinstance(sel, dict) or sel.get("schema") != "openharness.selection/1":
        return None
    return sel


# ---------- predictions artifact (ADR 0002 §4) ----------

_ACCURACY_HINTS = ("acc", "accuracy", "correct", "precision", "recall", "f1")


def find_predictions(run_dir, repo_root):
    """Path to a run's predictions artifact (manifest kind: predictions), or None."""
    return find_artifact(run_dir, repo_root, "predictions")


def load_records(path):
    """Per-sample records from a JSON array, JSONL, or {"records": [...]} file."""
    try:
        if path.endswith(".jsonl"):
            with open(path) as f:
                return [json.loads(line) for line in f if line.strip()]
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "predictions", "samples", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def sample_value(rec, metric_key):
    """Per-sample value for a metric: metrics{} > field > derived from y_true/y_pred."""
    if not isinstance(rec, dict):
        return None
    sub = rec.get("metrics")
    if isinstance(sub, dict) and isinstance(sub.get(metric_key), (int, float)) \
            and not isinstance(sub.get(metric_key), bool):
        return float(sub[metric_key])
    v = rec.get(metric_key)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    yt, yp = rec.get("y_true"), rec.get("y_pred")
    if yt is not None and yp is not None:
        correct = 1.0 if yt == yp else 0.0
        k = metric_key.lower()
        if any(h in k for h in _ACCURACY_HINTS):
            return correct
        if "error" in k or k in ("err", "loss"):
            return 1.0 - correct
    return None


def slice_fields(s):
    """Field list from --slices: 'a' -> ['a'], 'a,b' -> ['a','b'] (intersection)."""
    return [f.strip() for f in s.split(",") if f.strip()] if s else []


def group_records(records, fields, metric_key):
    """{field-value tuple: [per-sample metric values]} over records with all fields."""
    groups = {}
    for rec in records:
        if not isinstance(rec, dict) or any(rec.get(f) is None for f in fields):
            continue
        val = sample_value(rec, metric_key)
        if val is not None:
            groups.setdefault(tuple(str(rec[f]) for f in fields), []).append(val)
    return groups


def _dir_lower(row, higher_better):
    """Direction-of-interest lower bound of a row's delta CI, or None."""
    if row["ci"] is None:
        return None
    lo, hi = row["ci"]
    return lo if higher_better else -hi


def _worst_group(rows, higher_better, floor):
    """The honest headline: worst group + its floor verdict (ADR 0004 §2)."""
    judged = [r for r in rows if r["ci"] is not None]
    if judged:
        worst = min(judged, key=lambda r: _dir_lower(r, higher_better))
        low = _dir_lower(worst, higher_better)
        verdict = "below-floor" if (floor is not None and low < floor) else "ok"
    else:
        worst = min(rows, key=lambda r: r["delta"] if higher_better else -r["delta"])
        verdict = "undetermined"
    return {
        "field": worst["field"], "value": worst["value"], "metric": worst["metric"],
        "delta": worst["delta"], "ci": worst["ci"],
        "n": min(worst["baseline"]["n"], worst["candidate"]["n"]),
        "floor": floor, "verdict": verdict,
    }


def _robustness_summary(rows, higher_better, tol, floor):
    worst = _worst_group(rows, higher_better, floor)
    return {
        "worst_group": worst,
        "max_slice_gap": max(abs(r["delta"]) for r in rows),
        "tolerance": tol,
        "regressed_slices": [r["value"] for r in rows if r["verdict"] == "regressed"],
        "verdict": worst["verdict"],
    }


def compute_slices(base_pred, cand_pred, fields, metric_key, higher_better, tol,
                   incomparable, floor=None, n_boot=1000, min_samples=20,
                   alpha=0.05, seed_base=""):
    """(slices, robustness) with bootstrap group CIs + worst-group guarantee.

    Each row carries a percentile-bootstrap `ci` on its delta and a verdict
    (`regressed` when the direction-of-interest upper bound is below
    -tolerance, `improved` when the lower bound exceeds +tolerance, else
    `within-tolerance`; `undetermined` when either side is below
    `min_samples`). A declared `floor` (from EXP.md ## Robustness) turns the
    worst group `below-floor` when its bound falls under it.
    """
    if incomparable:
        na = {"not_applicable": "datasets are incomparable (dataset/split hash differs)"}
        return na, na
    fields = slice_fields(fields) if isinstance(fields, str) else list(fields or [])
    if not fields:
        na = {"not_applicable": "no slice field declared (--slices)"}
        return na, na
    if not (base_pred and cand_pred):
        na = {"not_applicable": "no predictions artifact registered in both runs"}
        return na, na
    bg = group_records(load_records(base_pred), fields, metric_key)
    cg = group_records(load_records(cand_pred), fields, metric_key)
    common = sorted(set(bg) & set(cg))
    if not common:
        na = {"not_applicable": f"slice field '{','.join(fields)}' or per-sample "
              f"'{metric_key}' values absent from the artifact"}
        return na, na
    label = ",".join(fields)
    rows = []
    for key in common:
        b_vals, c_vals = bg[key], cg[key]
        b, c = mean(b_vals), mean(c_vals)
        delta = c - b
        if len(b_vals) < min_samples or len(c_vals) < min_samples:
            ci, verdict = None, "undetermined"
        else:
            seed = zlib.crc32(f"{seed_base}:{label}:{'|'.join(key)}".encode())
            ci = bootstrap_delta_ci(b_vals, c_vals, n_boot, alpha, seed)
            perf_lo, perf_hi = _dir_bounds(ci, higher_better)
            verdict = ("regressed" if perf_hi < -tol
                       else "improved" if perf_lo > tol else "within-tolerance")
        rows.append({
            "field": label, "value": "|".join(key), "metric": metric_key,
            "baseline": {"mean": b, "n": len(b_vals)},
            "candidate": {"mean": c, "n": len(c_vals)},
            "delta": delta, "ci": ci, "verdict": verdict,
        })
    return rows, _robustness_summary(rows, higher_better, tol, floor)


def _prob_of(rec):
    p = rec.get("prob")
    if isinstance(p, (int, float)) and not isinstance(p, bool):
        return float(p)
    probs = rec.get("probs")
    if isinstance(probs, list) and len(probs) >= 2 and isinstance(probs[1], (int, float)):
        return float(probs[1])  # binary convention: index 1 = positive class
    return None


def _label_of(rec):
    y = rec.get("y_true")
    if isinstance(y, bool):
        return 1 if y else 0
    if isinstance(y, (int, float)) and not isinstance(y, bool):
        return int(y)
    return None


def calibration(records, bins=10):
    """Binary ECE / Brier / reliability bins from per-sample probabilities."""
    pairs = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        p, y = _prob_of(rec), _label_of(rec)
        if p is not None and y in (0, 1):
            pairs.append((min(1.0, max(0.0, p)), y))
    if not pairs:
        return None
    n = len(pairs)
    brier = sum((p - y) ** 2 for p, y in pairs) / n
    edges = [i / bins for i in range(bins + 1)]
    out, ece = [], 0.0
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        sel = [(p, y) for p, y in pairs if lo < p <= hi or (i == 0 and p == 0.0)]
        if not sel:
            continue
        conf = sum(p for p, _ in sel) / len(sel)
        acc = sum(y for _, y in sel) / len(sel)
        ece += (len(sel) / n) * abs(acc - conf)
        out.append({"bin": [round(lo, 4), round(hi, 4)], "count": len(sel),
                    "confidence": conf, "accuracy": acc})
    return {"ece": ece, "brier": brier, "bins": out, "n": n}


def error_analysis(records):
    """Confusion/error summary from per-sample y_true/y_pred, or None."""
    pairs = []
    for rec in records:
        if isinstance(rec, dict) and rec.get("y_true") is not None \
                and rec.get("y_pred") is not None:
            pairs.append((str(rec["y_true"]), str(rec["y_pred"])))
    if not pairs:
        return None
    labels = sorted({y for pair in pairs for y in pair})
    counts, confusions = {}, {}
    errors = 0
    for yt, yp in pairs:
        c = counts.setdefault(yt, {"support": 0, "correct": 0, "errors": 0})
        c["support"] += 1
        if yt == yp:
            c["correct"] += 1
        else:
            c["errors"] += 1
            errors += 1
            confusions[(yt, yp)] = confusions.get((yt, yp), 0) + 1
    per_class = []
    for label in labels:
        c = counts.get(label, {"support": 0, "correct": 0, "errors": 0})
        per_class.append({"label": label, "support": c["support"],
                          "errors": c["errors"],
                          "error_rate": (c["errors"] / c["support"]) if c["support"] else 0.0})
    top = sorted(confusions.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return {"n": len(pairs), "classes": labels, "per_class": per_class,
            "top_confusions": [{"true": t, "pred": p, "count": n} for (t, p), n in top],
            "total_errors": errors}


# ---------- cohort artifact + distribution shift (ADR 0004 §3) ----------

_PSI_EPS = 1e-6


def find_artifact(run_dir, repo_root, kind):
    """Path to a run's artifact of a given kind (manifest.json), or None."""
    man = compare.read_json(os.path.join(run_dir, "manifest.json"))
    for art in man.get("artifacts") or []:
        if not isinstance(art, dict) or art.get("kind") != kind:
            continue
        p = art.get("path")
        if not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(repo_root, p)
        if os.path.isfile(p):
            return p
    return None


def cohort_path(repo_root, cohort_id):
    """Conventional reference-cohort path: artifacts/cohorts/<id>/cohort.json."""
    return os.path.join(repo_root, "artifacts", "cohorts", cohort_id, "cohort.json")


def load_cohort(path):
    """A cohort doc {"schema","cohort","dataset","records":[...]}, or None."""
    doc = compare.read_json(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("records"), list):
        return None
    return doc


def feature_values(records, col):
    """Values of `col` from cohort/prediction records: features{col} or rec[col]."""
    vals = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        feats = rec.get("features")
        if isinstance(feats, dict) and feats.get(col) is not None:
            vals.append(feats[col])
        elif rec.get(col) is not None:
            vals.append(rec[col])
    return vals


def feature_kind(values):
    """'continuous' when every value is numeric, else 'categorical'."""
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "categorical"
    return "continuous"


def psi_categorical(ref_vals, ev_vals, eps=_PSI_EPS):
    """PSI over category frequency deltas (Laplace-smoothed)."""
    rc, ec = Counter(map(str, ref_vals)), Counter(map(str, ev_vals))
    cats = sorted(set(rc) | set(ec))
    nr, ne, k = sum(rc.values()), sum(ec.values()), len(cats)
    rows, psi = [], 0.0
    for c in cats:
        a = (rc.get(c, 0) + eps) / (nr + eps * k)
        b = (ec.get(c, 0) + eps) / (ne + eps * k)
        psi += (a - b) * math.log(a / b)
        rows.append({"category": c, "reference": round(a, 6), "evaluation": round(b, 6)})
    return psi, rows


def psi_continuous(ref_vals, ev_vals, bins=10, eps=_PSI_EPS):
    """PSI binned on the reference's deciles (Laplace-smoothed)."""
    ref = sorted(float(v) for v in ref_vals)
    n = len(ref)
    edges = sorted({ref[min(n - 1, int(i / bins * n))] for i in range(1, bins)})
    nb = len(edges) + 1

    def bucket(v):
        return bisect.bisect_right(edges, float(v))

    rc, ec = [0] * nb, [0] * nb
    for v in ref_vals:
        rc[bucket(v)] += 1
    for v in ev_vals:
        ec[bucket(v)] += 1
    rc = [c + eps for c in rc]
    ec = [c + eps for c in ec]
    tr, te = sum(rc), sum(ec)
    rows, psi, lo = [], 0.0, ref[0]
    for i in range(nb):
        a, b = rc[i] / tr, ec[i] / te
        psi += (a - b) * math.log(a / b)
        hi = edges[i] if i < len(edges) else ref[-1]
        rows.append({"lo": round(lo, 6), "hi": round(hi, 6),
                     "reference": round(a, 6), "evaluation": round(b, 6)})
        lo = hi
    return psi, rows


def build_shift(repo_root, cand_dir, cand_pred, reference, features, threshold):
    """{reference, threshold, features, verdict} or {"not_applicable": reason}.

    PSI of each declared feature between the reference cohort and the
    evaluation cohort (the evaluated run's cohort or predictions artifact).
    A signature mismatch with the reference is INCOMPARABLE, not a claim.
    """
    if not reference:
        return {"not_applicable": "no shift reference cohort declared"}
    if not features:
        return {"not_applicable": "no shift features declared"}
    ref_doc = load_cohort(cohort_path(repo_root, reference))
    if ref_doc is None:
        return {"not_applicable": f"reference cohort '{reference}' not found or unreadable"}
    ref_sig = ref_doc.get("dataset")
    eval_sig = compare.dataset_signature(cand_dir) if cand_dir else None
    if ref_sig and eval_sig and ref_sig != eval_sig:
        return {"not_applicable": "reference cohort signature differs from the "
                                  "evaluated run (INCOMPARABLE)"}
    eval_records = None
    if cand_dir:
        cpath = find_artifact(cand_dir, repo_root, "cohort")
        cdoc = load_cohort(cpath) if cpath else None
        if cdoc is not None:
            eval_records = cdoc["records"]
    if eval_records is None and cand_pred:
        eval_records = load_records(cand_pred)
    if not eval_records:
        return {"not_applicable": "no evaluation cohort (cohort or predictions "
                                  "artifact) available"}
    out, any_shifted = [], False
    for col in features:
        rv = feature_values(ref_doc["records"], col)
        ev = feature_values(eval_records, col)
        if not rv or not ev:
            out.append({"name": col, "kind": None, "psi": None,
                        "verdict": "undetermined"})
            continue
        kind = feature_kind(rv + ev)
        psi, detail = (psi_continuous(rv, ev) if kind == "continuous"
                       else psi_categorical(rv, ev))
        verdict = "shifted" if psi > threshold else "stable"
        any_shifted = any_shifted or verdict == "shifted"
        entry = {"name": col, "kind": kind, "psi": round(psi, 6), "verdict": verdict}
        entry["bins" if kind == "continuous" else "categories"] = detail
        out.append(entry)
    return {"reference": reference, "threshold": threshold,
            "features": out, "verdict": "shifted" if any_shifted else "stable"}


# ---------- contract check (--check) ----------

REQUIRED_SECTIONS = ("## Comparison", "## Significance", "## Criteria",
                     "## Per-slice", "## Calibration", "## Error analysis",
                     "## Verdict")


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def exp_criteria_metrics(expd):
    """Metric names from EXP.md's '## Success criteria' table, or []."""
    text = _read(os.path.join(expd, "EXP.md"))
    m = re.search(r"##\s+Success criteria(.*?)(?=\n##\s|\Z)", text, re.DOTALL)
    if not m:
        return []
    metrics = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        first = line.strip("|").split("|")[0].strip()
        if not first or first.lower() == "metric" or set(first) <= set("-: ") or "<<" in first:
            continue
        metrics.append(first)
    return metrics


def _plan_value(section, label):
    """The raw value of a 'Label: value' line, or None (placeholders excluded)."""
    m = re.search(rf"{label}\s*:\s*(.+)", section, re.IGNORECASE)
    if not m:
        return None
    val = m.group(1).strip()
    if "<<" in val or ">>" in val or val.lower() in ("none", "n/a", ""):
        return None
    return val


def parse_robustness_plan(expd):
    """EXP.md's '## Robustness' plan: floors and shift declarations, or None.

    The plan is a commitment authored before the run
    (robustness-contract.md §4); 'none' or an unfilled `<<...>>` placeholder
    records without gating.
    """
    text = _read(os.path.join(expd, "EXP.md"))
    m = re.search(r"^##\s+Robustness\b(.*?)(?=^##\s|\Z)",
                  text, re.DOTALL | re.MULTILINE)
    if not m:
        return None
    section = m.group(1)
    plan = {"declared": True, "worst_group_floor": None,
            "shift_features": [], "shift_reference": None, "shift_threshold": None}
    floor = _plan_value(section, "Worst-group floor")
    if floor:
        nums = re.findall(r"[-+]?\d*\.?\d+", floor)
        if nums:
            plan["worst_group_floor"] = float(nums[0])
    feats = _plan_value(section, "Shift features")
    if feats:
        plan["shift_features"] = [f.strip() for f in feats.split(",") if f.strip()]
    plan["shift_reference"] = _plan_value(section, "Shift reference")
    thr = _plan_value(section, "Shift threshold")
    if thr:
        nums = re.findall(r"[-+]?\d*\.?\d+", thr)
        if nums:
            plan["shift_threshold"] = float(nums[0])
    return plan


def check(expd, repo_root=None):
    """Validate EVALUATION.md against evaluation-contract.md. Returns problems."""
    problems = []
    text = _read(os.path.join(expd, "EVALUATION.md"))
    if not text.strip():
        return ["EVALUATION.md missing or empty"]
    if "<<" in text and ">>" in text:
        problems.append("EVALUATION.md still contains <<...>> placeholders")
    for section in REQUIRED_SECTIONS:
        if section not in text:
            problems.append(f"EVALUATION.md missing required section: {section}")
    ev = compare.read_json(os.path.join(expd, "evaluation.json"))
    if not ev:
        problems.append("evaluation.json missing or unreadable")
    else:
        comps = ev.get("comparisons")
        for c in comps if isinstance(comps, list) else []:
            metric = c.get("metric") if isinstance(c, dict) else None
            if metric and metric not in text:
                problems.append(f"metric '{metric}' in evaluation.json absent from EVALUATION.md")
        for rid in (ev.get("baseline") or []) + (ev.get("candidates") or []):
            if isinstance(rid, str) and rid not in text:
                problems.append(f"run-id '{rid}' in evaluation.json absent from EVALUATION.md")
        problems.extend(selection_consistency(expd, ev, text))
    for metric in exp_criteria_metrics(expd):
        if metric not in text:
            problems.append(f"EXP.md success criterion '{metric}' absent from EVALUATION.md")
    problems.extend(robustness_consistency(expd, text))
    problems.extend(reproducibility_consistency(expd, text))
    return problems


def robustness_consistency(expd, text):
    """When EXP.md declares a `## Robustness` plan, EVALUATION.md must state it.

    A declared plan commits the experiment to a worst-group result and a shift
    result; the prose must surface both — the worst-group line and the shift
    line (or `not applicable — <reason>`). Absent a declared plan this is a
    no-op (robustness-contract.md §4-§5).
    """
    if not parse_robustness_plan(expd):
        return []
    low = text.lower()
    problems = []
    if "worst-group" not in low and "worst group" not in low:
        problems.append("EXP.md declares a '## Robustness' plan but EVALUATION.md "
                        "states no worst-group result (robustness-contract.md)")
    if "shift" not in low:
        problems.append("EXP.md declares a '## Robustness' plan but EVALUATION.md "
                        "states no shift result (robustness-contract.md)")
    return problems


def parse_reproduction_plan(expd):
    """EXP.md's `## Reproducibility` plan, or None.

    The plan is a commitment authored before the run
    (reproducibility-contract.md); `Reproduce: no` (or "none") or an unfilled
    `<<...>>` placeholder records without gating.
    """
    text = _read(os.path.join(expd, "EXP.md"))
    m = re.search(r"^##\s+Reproducibility\b(.*?)(?=^##\s|\Z)",
                  text, re.DOTALL | re.MULTILINE)
    if not m:
        return None
    section = m.group(1)
    raw = _plan_value(section, "Reproduce")
    plan = {"declared": True,
            "required": bool(raw) and raw.strip().lower().startswith("yes")}
    tol = _plan_value(section, "Reproduction tolerance")
    if tol:
        nums = re.findall(r"[-+]?\d*\.?\d+", tol)
        if nums:
            plan["tolerance"] = float(nums[0])
    plan["of"] = _plan_value(section, "Reproduction of")
    return plan


def reproducibility_consistency(expd, text):
    """When EXP.md declares a `Reproduce: yes` plan, EVALUATION.md must state it.

    The prose must surface the reproduction verdict (or `not applicable —
    <reason>`). Absent a declared plan, or `Reproduce: no`, this is a no-op
    (reproducibility-contract.md).
    """
    plan = parse_reproduction_plan(expd)
    if not plan or not plan.get("required"):
        return []
    low = text.lower()
    if "reproduc" not in low and "not applicable" not in low:
        return ["EXP.md declares a 'Reproduce: yes' plan but EVALUATION.md "
                "states no reproduction result (reproducibility-contract.md)"]
    return []


def selection_consistency(expd, ev, text):
    """Cross-check evaluation.json's `selection` block against the record (P3.4).

    A claim resting on a recorded search must cite that search: the selected
    and confirmation run-ids appear in the prose, the block agrees with
    `selection.json`, and no `improved` verdict stands on an unconfirmed
    selected candidate.
    """
    problems = []
    sel_rec = selection_block(expd)
    sel_block = ev.get("selection")
    if isinstance(sel_block, dict):
        cited = [sel_block.get("selected")]
        cited += [c for c in (sel_block.get("confirmation") or []) if isinstance(c, str)]
        for rid in cited:
            if isinstance(rid, str) and rid and rid not in text:
                problems.append(f"selection run-id '{rid}' in evaluation.json "
                                "absent from EVALUATION.md")
        if sel_rec is not None:
            if sel_block.get("trials") != sel_rec.get("trials"):
                problems.append("evaluation.json selection.trials disagrees with selection.json")
            if sel_block.get("selected") != sel_rec.get("selected"):
                problems.append("evaluation.json selection.selected disagrees with selection.json")
            if bool(sel_block.get("confirmed")) != bool(sel_rec.get("confirmed")):
                problems.append("evaluation.json selection.confirmed disagrees with selection.json")
    elif isinstance(sel_rec, dict) and isinstance(sel_rec.get("trials"), int) \
            and sel_rec["trials"] > 1:
        problems.append("selection.json records a search (K > 1) but evaluation.json "
                        "has no selection block")
    if isinstance(sel_rec, dict) and isinstance(sel_rec.get("trials"), int) \
            and sel_rec["trials"] > 1 and not sel_rec.get("confirmed"):
        for c in ev.get("comparisons") or []:
            if isinstance(c, dict) and c.get("metric") == sel_rec.get("metric") \
                    and c.get("verdict") == "improved":
                problems.append("evaluation.json reports 'improved' for the selected "
                                "metric without a confirmation")
    return problems


def build(args):
    repo_root = os.path.abspath(args.repo_root)
    base_ids = split_ids(args.baseline)
    cand_ids = split_ids(args.candidate)
    exp_path = (os.path.join(repo_root, "experiments", args.exp)
                if args.exp else None)
    sel = selection_block(exp_path) if exp_path else None
    sel_trials = (sel.get("trials") if isinstance(sel, dict)
                  and isinstance(sel.get("trials"), int) else 0)
    sel_metric = (sel or {}).get("metric")
    sel_selected = (sel or {}).get("selected")
    raw_conf = (sel or {}).get("confirmation")
    sel_conf = ([c for c in raw_conf if isinstance(c, str)]
                if isinstance(raw_conf, list) else [])

    wanted = base_ids + cand_ids
    for c in sel_conf:
        if c not in wanted and compare.find_run_dir(repo_root, args.exp, c):
            wanted.append(c)

    exp_name, per_run = compare.collect_samples(repo_root, args.exp, args.export, wanted)
    missing = [i for i in base_ids + cand_ids if i not in per_run]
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
        reported_from = "candidate"
        # A confirmed selection reports the confirmation's estimate, not the
        # winner's (selection-contract.md §4): swap in the fresh runs' values.
        if sel_trials > 1 and key == sel_metric and (sel or {}).get("confirmed"):
            avail = [i for i in sel_conf if i in per_run
                     and isinstance(per_run[i].get("metrics"), dict)
                     and key in per_run[i]["metrics"]]
            if avail:
                cvals = [per_run[i]["metrics"][key] for i in avail]
                reported_from = "confirmation"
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
            "reported_from": reported_from,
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

    # A best-of-K candidate may not stand as `improved` without a confirmation
    # (selection-contract.md §4): demote an unconfirmed selected candidate.
    if sel_trials > 1 and sel_selected in cand_ids \
            and not (sel or {}).get("confirmed"):
        for c in comparisons:
            if c["metric"] == sel_metric and c["verdict"] == "improved":
                c["verdict"] = "within-noise"
                c["demoted"] = ("selected candidate is unconfirmed "
                                "(selection-contract.md)")

    # predictions-derived sections: slices/robustness + calibration (ADR 0002 §3-4)
    base_dir = per_run[base_ids[0]].get("dir")
    cand_dir = per_run[cand_ids[0]].get("dir")
    primary = args.metric or shared[0]
    higher_better = compare.higher_is_better(primary)
    base_pred = find_predictions(base_dir, repo_root) if base_dir else None
    cand_pred = find_predictions(cand_dir, repo_root) if cand_dir else None

    plan = parse_robustness_plan(exp_path) if exp_path else None
    floor = plan.get("worst_group_floor") if plan else None
    slices, robustness = compute_slices(
        base_pred, cand_pred, args.slices, primary, higher_better,
        args.slice_tolerance, incomparable, floor=floor,
        n_boot=args.bootstrap, min_samples=args.bootstrap_min_samples,
        alpha=args.alpha, seed_base=exp_name)

    calib = None
    for pred in (cand_pred, base_pred):
        if pred:
            calib = calibration(load_records(pred))
            if calib is not None:
                break
    if calib is None:
        calib = {"not_applicable":
                 "no per-sample probabilities in a predictions artifact"}

    err = None
    for pred in (cand_pred, base_pred):
        if pred:
            err = error_analysis(load_records(pred))
            if err is not None:
                break
    if err is None:
        err = {"not_applicable":
               "no per-sample y_true/y_pred in a predictions artifact"}

    shift_reference = args.shift_reference or (plan or {}).get("shift_reference")
    shift_features = (split_ids(args.shift_features) if args.shift_features
                      else (plan or {}).get("shift_features") or [])
    shift_threshold = (args.shift_threshold if args.shift_threshold is not None
                       else (plan or {}).get("shift_threshold"))
    if shift_threshold is None:
        shift_threshold = 0.25
    shift = build_shift(repo_root, cand_dir, cand_pred,
                        shift_reference, shift_features, shift_threshold)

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
        "slices": slices,
        "robustness": robustness,
        "shift": shift,
        "calibration": calib,
        "error_analysis": err,
    }
    if sel:
        doc["selection"] = {
            "trials": sel.get("trials"),
            "select_split": sel.get("select_split"),
            "report_split": sel.get("report_split"),
            "selected": sel.get("selected"),
            "confirmation": sel_conf,
            "confirmed": bool(sel.get("confirmed")),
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

    if isinstance(doc.get("slices"), list):
        print("\nslices:")
        for s in doc["slices"]:
            ci = ("—" if s.get("ci") is None
                  else f"[{s['ci'][0]:+.3g},{s['ci'][1]:+.3g}]")
            print(f"  {s['field']}={s['value']:<10} {s['metric']} "
                  f"base={s['baseline']['mean']:.4g} cand={s['candidate']['mean']:.4g} "
                  f"Δ={s['delta']:+.3g} ci={ci}  {s['verdict']}")
        r = doc["robustness"]
        wg = r.get("worst_group", {})
        print(f"  worst group: {wg.get('field')}={wg.get('value')} "
              f"Δ={wg.get('delta')} floor={wg.get('floor')}  {r['verdict']}")

    sh = doc.get("shift")
    if isinstance(sh, dict) and "features" in sh:
        print(f"\nshift (ref={sh['reference']}, threshold={sh['threshold']}): "
              f"{sh['verdict']}")
        for f in sh["features"]:
            psi = "—" if f.get("psi") is None else f"{f['psi']:.3g}"
            print(f"  {f['name']:<12} {str(f.get('kind')):<10} PSI={psi}  {f['verdict']}")
    elif isinstance(sh, dict) and "not_applicable" in sh:
        print(f"\nshift: not applicable — {sh['not_applicable']}")

    cal = doc.get("calibration")
    if isinstance(cal, dict) and "ece" in cal:
        print(f"\ncalibration: ECE={cal['ece']:.4g}  Brier={cal['brier']:.4g}  "
              f"n={cal['n']}")

    ea = doc.get("error_analysis")
    if isinstance(ea, dict) and "total_errors" in ea:
        print(f"\nerror analysis: {ea['total_errors']}/{ea['n']} errors "
              f"across {len(ea['classes'])} classes")
        for tc in ea["top_confusions"][:3]:
            print(f"  {tc['true']} → {tc['pred']}: {tc['count']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", help="experiment name")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--export", help="track.py export JSON instead of run dirs")
    ap.add_argument("--baseline", help="baseline run-id[,run-id…]")
    ap.add_argument("--candidate", help="candidate run-id[,run-id…]")
    ap.add_argument("--metric", default=None, help="restrict to one metric key")
    ap.add_argument("--slices", default=None,
                    help="predictions-artifact column(s) to slice by (e.g. group, "
                         "or a,b for their intersection)")
    ap.add_argument("--slice-tolerance", type=float, default=0.0,
                    help="allowed per-slice regression before a slice is flagged (default 0)")
    ap.add_argument("--bootstrap", type=int, default=1000,
                    help="bootstrap resamples per group interval (default 1000)")
    ap.add_argument("--bootstrap-min-samples", type=int, default=20,
                    help="min per-side samples before a group is judged (default 20)")
    ap.add_argument("--shift-reference", default=None,
                    help="reference cohort-id (artifacts/cohorts/<id>/cohort.json)")
    ap.add_argument("--shift-features", default=None,
                    help="covariate column(s) to compare, comma-separated")
    ap.add_argument("--shift-threshold", type=float, default=None,
                    help="PSI above which a feature is flagged (default 0.25)")
    ap.add_argument("--split", default="test", help="held-out split judged (default: test)")
    ap.add_argument("--alpha", type=float, default=0.05, help="significance level (default 0.05)")
    ap.add_argument("--out", default=None, help="output path (default experiments/<exp>/evaluation.json)")
    ap.add_argument("--check", action="store_true",
                    help="validate EVALUATION.md against the contract (exit 1 on violation)")
    args = ap.parse_args()

    if args.check:
        if not args.exp:
            ap.error("--check requires --exp")
        expd = os.path.join(os.path.abspath(args.repo_root), "experiments", args.exp)
        problems = check(expd)
        if problems:
            for p in problems:
                print(f"FAIL: {p}", file=sys.stderr)
            return 1
        print(f"OK: EVALUATION.md for '{args.exp}' satisfies the evaluation contract")
        return 0

    if not args.exp and not args.export:
        ap.error("--exp or --export required")
    if not args.baseline or not args.candidate:
        ap.error("--baseline and --candidate are required (or use --check)")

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
