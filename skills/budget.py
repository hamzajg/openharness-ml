#!/usr/bin/env python3
"""budget — reconcile the compute ledger against the declared budget (ADR 0006).

The per-run `cost.json` files (ADR 0006 P6.1) are the evidence of spend; this
skill derives the ledger from them, compares it to the `Budget:` line in
`EXP.md ## Compute budget`, and writes
`experiments/<name>/budget.json` (schema `openharness.budget/1`, see
`SELF/blocks/budget-contract.md`).

The ledger is *derived*, never maintained: summing the recorded runs'
`cost.json` units is the single source of truth. `remaining` is budget minus
spend (negative when over); `over` lists the units at or over cap; `projected`
adds the declared `Estimated cost per run` to the spend; `waiver` surfaces a
recorded `Waiver:` reason.

Usage:
  budget.py --exp <name> [--repo-root .]           # reconcile, write budget.json
  budget.py --exp <name> --check [--repo-root .]   # validate, exit 0/7/2

Exit codes: 0 within cap (or over with a recorded waiver) · 7 over cap without
a waiver, or a stale/invalid budget.json · 2 usage/data error. Stdlib only,
deterministic, no network.
"""

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oracle  # noqa: E402

SCHEMA = "openharness.budget/1"
BODY = ("budget", "spent", "remaining", "projected", "over", "verdict", "waiver")


def read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def write_json(path, doc):
    with open(path, "w") as f:
        json.dump(doc, f, indent=2, sort_keys=True)
        f.write("\n")


def exp_dir(args):
    root = os.path.abspath(args.repo_root)
    d = os.path.join(root, "experiments", args.exp)
    if not os.path.isdir(d):
        return None, f"experiment dir not found: {d}"
    return (root, d, args.exp), None


def _budget_section(exp_md):
    m = re.search(r"##\s+Compute budget(.*?)(?=\n##\s|\Z)", exp_md, re.DOTALL)
    return m.group(1) if m else ""


def _unit_key(unit):
    return "runs" if unit.startswith("run") or unit.startswith("iter") else unit.replace("_", "-")


def parse_estimate(exp_md):
    """The declared `Estimated cost per run` -> {unit: amount} or {} (ADR 0006 §5)."""
    body = _budget_section(exp_md)
    m = re.search(r"Est(?:imated)?\s+cost\s+per\s+run\s*:\s*([^\n]+)", body, re.IGNORECASE)
    if not m:
        return {}
    text = m.group(1).lower()
    if "<<" in text or ">>" in text:
        return {}
    est = {}
    for amount, unit in re.findall(
            r"(\d+(?:\.\d+)?)\s*(gpu-hours|cpu-hours|gpu_hours|cpu_hours|runs?|iterations?)",
            text):
        est[_unit_key(unit)] = float(amount)
    return est


def parse_waiver(exp_md):
    """A recorded `Waiver:` reason, or None (placeholders/none excluded)."""
    m = re.search(r"(?im)^-\s*Waiver\s*:\s*(.+)$", _budget_section(exp_md))
    if not m:
        return None
    val = m.group(1).strip()
    if not val or "<<" in val or ">>" in val or val.lower() in ("none", "n/a"):
        return None
    return val


def derive_ledger(expd):
    """The compute ledger derived from the recorded runs' cost.json (ADR 0006 §3).

    One source of truth — the run directories. `runs` is the number of recorded
    runs (a run with a `cost.json`); gpu-hours/cpu-hours are the summed units.
    """
    ledger = {"runs": 0.0, "gpu-hours": 0.0, "cpu-hours": 0.0}
    runs_dir = os.path.join(expd, "runs")
    if os.path.isdir(runs_dir):
        for name in sorted(os.listdir(runs_dir)):
            doc = read_json(os.path.join(runs_dir, name, "cost.json"))
            if not isinstance(doc, dict):
                continue
            ledger["runs"] += 1
            units = doc.get("units") or {}
            for u in oracle.COST_UNITS:
                v = units.get(u)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    ledger[u] += v
    return ledger


def reconcile(expd, name):
    """Reconcile the derived ledger against the declared budget -> budget.json."""
    exp_md = read_text(os.path.join(expd, "EXP.md"))
    budget = oracle.parse_budget(exp_md) or {}
    spent = derive_ledger(expd)
    estimate = parse_estimate(exp_md)
    waiver = parse_waiver(exp_md)

    remaining = {}
    for u in spent:
        remaining[u] = round(budget[u] - spent[u], 6) if u in budget else None
    projected = {u: round(spent.get(u, 0.0) + amt, 6) for u, amt in estimate.items()}
    over = sorted(u for u, cap in budget.items() if cap and spent.get(u, 0.0) >= cap)
    return {
        "schema": SCHEMA,
        "experiment": name,
        "budget": budget,
        "spent": spent,
        "remaining": remaining,
        "projected": projected,
        "over": over,
        "waiver": waiver,
        "verdict": "over" if over else "ok",
    }


def validate_budget(expd):
    """Return a list of problems with budget.json (empty = compliant)."""
    path = os.path.join(expd, "budget.json")
    doc = read_json(path)
    if doc is None:
        if not os.path.isfile(path):
            return ["budget.json missing — reconcile with `budget.py --exp <name>`"]
        return ["budget.json does not parse"]
    if not isinstance(doc, dict):
        return ["budget.json is not a JSON object"]
    problems = []
    if doc.get("schema") != SCHEMA:
        problems.append(f"budget.json schema must be {SCHEMA}")
    if not (isinstance(doc.get("experiment"), str) and doc["experiment"]):
        problems.append("budget.json needs an experiment name")
    live = reconcile(expd, doc.get("experiment") or os.path.basename(expd))
    if {k: doc.get(k) for k in BODY} != {k: live.get(k) for k in BODY}:
        problems.append("budget.json is stale — reconcile it against the live "
                        "ledger and EXP.md")
    if live["over"] and not live["waiver"]:
        problems.append("spend is at or over cap for "
                        + ", ".join(live["over"]) + " with no recorded waiver")
    return problems


def summarize(doc):
    print(f"budget: {doc['experiment']}  verdict={doc['verdict']}")
    print(f"  budget:  {json.dumps(doc['budget'], sort_keys=True)}")
    print(f"  spent:   {json.dumps(doc['spent'], sort_keys=True)}")
    print(f"  remaining: {json.dumps(doc['remaining'], sort_keys=True)}")
    if doc["projected"]:
        print(f"  projected: {json.dumps(doc['projected'], sort_keys=True)}")
    if doc["over"]:
        print(f"  over: {', '.join(doc['over'])}")
    if doc["waiver"]:
        print(f"  waiver: {doc['waiver']}")


def cmd_reconcile(args, ctx):
    root, expd, name = ctx
    doc = reconcile(expd, name)
    out = os.path.join(expd, "budget.json")
    write_json(out, doc)
    summarize(doc)
    print(f"\nwrote {out}")
    return 0


def cmd_check(args, ctx):
    root, expd, name = ctx
    problems = validate_budget(expd)
    if problems:
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        return 7
    print(f"OK: budget for '{name}' is within cap")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", required=True, help="experiment name")
    ap.add_argument("--repo-root", default=".", help="repo root (default: cwd)")
    ap.add_argument("--check", action="store_true",
                    help="validate budget.json against the live ledger")
    args = ap.parse_args()

    val, err = exp_dir(args)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    return cmd_check(args, val) if args.check else cmd_reconcile(args, val)


if __name__ == "__main__":
    sys.exit(main())
