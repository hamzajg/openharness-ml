#!/usr/bin/env python3
"""selection — record the search and freeze the selection (ADR 0003).

A candidate chosen as the best of K configs is not a result until K is
recorded, the significance is corrected for it, and the winner is confirmed
on data it was not selected on (`SELF/blocks/selection-contract.md`).

Two artifacts under `experiments/<name>/`:

  - `trials.json`    (schema `openharness.trials/1`)    — append-only ledger:
    every config scored while searching (one `/tune` point or loop iteration
    per trial).
  - `selection.json` (schema `openharness.selection/1`) — the checked record:
    which trial won, K, the splits, the correction, and the confirmation.

The selection correction (Sidak/Bonferroni) and the mandatory confirmation
when K > 1 are added by ADR 0003 phases P3.2/P3.3.

Usage:
  selection.py --exp <name> --record --run <run-id> [--source tune|loop]
               [--iteration N] [--metric <key>] [--repo-root .]
  selection.py --exp <name> --finalize --selected <run-id>
               [--metric <key>] [--select-split val] [--report-split test]
               [--repo-root .]
  selection.py --exp <name> --check [--repo-root .]

Exit 0 on success/compliant, 1 when `--check` finds a violation, 2 on
usage/data errors.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

TRIALS_SCHEMA = "openharness.trials/1"
SELECTION_SCHEMA = "openharness.selection/1"


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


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


def parse_search_plan(exp_md):
    """Parse EXP.md '## Search plan' -> {planned, metric, select_split, report_split}."""
    plan = {"planned": None, "metric": None,
            "select_split": None, "report_split": None}
    m = re.search(r"##\s+Search plan(.*?)(?=\n##\s|\Z)", exp_md, re.DOTALL)
    if not m:
        return plan
    body = m.group(1)

    def field(name):
        fm = re.search(rf"(?im)^-\s*{name}\s*:\s*(.+)$", body)
        return fm.group(1).strip() if fm else None

    planned = field("Planned trials")
    if planned and planned.lower() != "none":
        pm = re.match(r"(\d+)", planned)
        if pm:
            plan["planned"] = int(pm.group(1))
    metric = field("Selection metric")
    if metric and not metric.startswith("<<"):
        plan["metric"] = metric.split()[-1]
    for key, label in (("select_split", "Select split"),
                       ("report_split", "Report split")):
        val = field(label)
        if val and not val.startswith("<<"):
            plan[key] = val.split()[0]
    return plan


def load_ledger(expd):
    return read_json(os.path.join(expd, "trials.json"))


def ledger_trial_ids(ledger):
    if not isinstance(ledger, dict):
        return []
    trials = ledger.get("trials")
    if not isinstance(trials, list):
        return []
    return [t["run_id"] for t in trials
            if isinstance(t, dict) and isinstance(t.get("run_id"), str)]


def run_metrics(expd, run_id):
    rd = os.path.join(expd, "runs", run_id)
    return read_json(os.path.join(rd, "metrics.json")) or {}


def cmd_record(args, ctx):
    root, expd, name = ctx
    ledger = load_ledger(expd) or {"schema": TRIALS_SCHEMA, "experiment": name,
                                   "planned": None, "metric": None, "trials": []}
    plan = parse_search_plan(read_text(os.path.join(expd, "EXP.md")))
    ledger["planned"] = plan["planned"]
    metric = args.metric or plan["metric"] or ledger.get("metric")
    if metric:
        ledger["metric"] = metric
    for t in ledger.get("trials", []):
        if t.get("run_id") == args.run:
            print(f"trial for {args.run} already recorded")
            return 0
    value = None
    if metric:
        metrics = run_metrics(expd, args.run)
        v = metrics.get(metric)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            value = float(v)
    trial = {"trial_id": f"t{len(ledger.get('trials', [])) + 1}",
             "run_id": args.run, "source": args.source,
             "iteration": args.iteration, "value": value}
    ledger.setdefault("trials", []).append(trial)
    write_json(os.path.join(expd, "trials.json"), ledger)
    print(f"recorded trial {trial['trial_id']} ({args.run}"
          + (f", {metric}={value}" if value is not None else "") + ")")
    return 0


def cmd_finalize(args, ctx):
    root, expd, name = ctx
    ledger = load_ledger(expd)
    ids = ledger_trial_ids(ledger)
    if not ids:
        print("error: no trials recorded — run `selection.py --record` first",
              file=sys.stderr)
        return 2
    if args.selected not in ids:
        print(f"error: selected run {args.selected} is not a recorded trial",
              file=sys.stderr)
        return 2
    plan = parse_search_plan(read_text(os.path.join(expd, "EXP.md")))
    metric = args.metric or (ledger or {}).get("metric") or plan["metric"]
    sel = {
        "schema": SELECTION_SCHEMA,
        "experiment": name,
        "generated": utcnow(),
        "metric": metric,
        "select_split": args.select_split or plan["select_split"] or "val",
        "report_split": args.report_split or plan["report_split"] or "test",
        "trials": len(ids),
        "trial_ids": ids,
        "selected": args.selected,
    }
    write_json(os.path.join(expd, "selection.json"), sel)
    print(f"selection frozen: selected={args.selected} K={len(ids)} "
          f"({sel['select_split']}→{sel['report_split']})")
    return 0


def validate_selection(expd):
    """Return a list of problems with selection.json (empty = compliant)."""
    problems = []
    ledger = load_ledger(expd)
    ids = ledger_trial_ids(ledger)
    k = len(ids)
    path = os.path.join(expd, "selection.json")
    sel = read_json(path)
    if sel is None:
        if not os.path.isfile(path):
            if k > 1:
                problems.append(f"selection.json missing while K={k} trials are "
                                "recorded — a search requires a selection record")
            return problems
        problems.append("selection.json does not parse")
        return problems
    if not isinstance(sel, dict):
        return ["selection.json is not a JSON object"]
    if sel.get("schema") != SELECTION_SCHEMA:
        problems.append(f"selection.json schema must be {SELECTION_SCHEMA}")
    if not isinstance(sel.get("experiment"), str) or not sel["experiment"]:
        problems.append("selection.json needs an experiment name")
    if not (isinstance(sel.get("selected"), str) and sel["selected"]):
        problems.append("selection.json needs a selected run-id")
    tids = sel.get("trial_ids")
    if not isinstance(tids, list) or not all(isinstance(x, str) and x for x in tids):
        problems.append("selection.json trial_ids must be a list of run-ids")
        tids = []
    if sel.get("trials") != len(tids):
        problems.append(f"selection.json trials={sel.get('trials')} must equal "
                        f"len(trial_ids)={len(tids)}")
    if tids and sel.get("selected") not in tids:
        problems.append("selection.json selected run-id is not in trial_ids")
    if k:
        if sel.get("trials") != k:
            problems.append(f"selection.json trials={sel.get('trials')} disagrees "
                            f"with the ledger ({k} trials)")
        if sorted(tids) != sorted(ids):
            problems.append("selection.json trial_ids disagree with the ledger")
    return problems


def cmd_check(args, ctx):
    root, expd, name = ctx
    problems = validate_selection(expd)
    if problems:
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        return 1
    print(f"OK: selection for '{name}' satisfies the selection contract")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", required=True, help="experiment name")
    ap.add_argument("--repo-root", default=".", help="repo root (default: cwd)")
    ap.add_argument("--record", action="store_true", help="append a trial")
    ap.add_argument("--finalize", action="store_true", help="write selection.json")
    ap.add_argument("--check", action="store_true", help="validate selection.json")
    ap.add_argument("--run", default=None, help="run-id (with --record)")
    ap.add_argument("--source", default="tune", choices=["tune", "loop"])
    ap.add_argument("--iteration", type=int, default=0)
    ap.add_argument("--selected", default=None, help="winning run-id (with --finalize)")
    ap.add_argument("--metric", default=None, help="ranking metric key")
    ap.add_argument("--select-split", default=None)
    ap.add_argument("--report-split", default=None)
    args = ap.parse_args()

    chosen = [a for a in ("record", "finalize", "check") if getattr(args, a)]
    if len(chosen) != 1:
        ap.error("choose exactly one of --record, --finalize, --check")
    if args.record and not args.run:
        ap.error("--record requires --run")
    if args.finalize and not args.selected:
        ap.error("--finalize requires --selected")

    val, err = exp_dir(args)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    handler = {"record": cmd_record, "finalize": cmd_finalize, "check": cmd_check}
    return handler[chosen[0]](args, val)


if __name__ == "__main__":
    sys.exit(main())
