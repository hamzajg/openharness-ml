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
               [--confirmation <run-id[,…]>]
               [--metric <key>] [--correction sidak|bonferroni] [--p <float>]
               [--select-split val] [--report-split test] [--repo-root .]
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


# ---------- selection correction (ADR 0003 §3) ----------

CORRECTIONS = ("sidak", "bonferroni")


def sidak(p, k):
    """Šidák: 1 − (1 − p)^K — P(at least one of K looks this good by chance)."""
    return 1.0 - (1.0 - p) ** k


def bonferroni(p, k):
    """Bonferroni: min(1, K·p) — conservative, order-free."""
    return min(1.0, k * p)


def apply_correction(method, p, k):
    """Correct a candidate p for K trials; None when there was no search."""
    if p is None or k <= 1:
        return None
    return bonferroni(p, k) if method == "bonferroni" else sidak(p, k)


def candidate_p(expd, metric):
    """The selected metric's p from evaluation.json (reused from evaluate.py)."""
    ev = read_json(os.path.join(expd, "evaluation.json"))
    if not isinstance(ev, dict):
        return None
    for c in ev.get("comparisons") or []:
        if isinstance(c, dict) and c.get("metric") == metric:
            v = c.get("p_value")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
    return None


def parse_ids(text):
    """Parse a comma/space separated run-id list; empty -> []."""
    if not text:
        return []
    return [x for x in re.split(r"[,\s]+", text.strip()) if x]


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
    k = len(ids)
    conf = parse_ids(args.confirmation)
    if k > 1:
        if not conf:
            print("error: K > 1 requires --confirmation <run-id[,…]> distinct "
                  "from the trials and the selected run", file=sys.stderr)
            return 2
        reused = [c for c in conf if c in ids or c == args.selected]
        if reused:
            print(f"error: confirmation run(s) must be distinct from the trials "
                  f"and the selected run: {', '.join(reused)}", file=sys.stderr)
            return 2
        confirmed = True
    else:
        if conf:
            print("error: --confirmation is only for a search (K > 1)",
                  file=sys.stderr)
            return 2
        confirmed = False
    p_sel = args.p if args.p is not None else candidate_p(expd, metric)
    if k <= 1:
        correction, p_adj = "not_applicable", None
    else:
        correction = args.correction
        p_adj = apply_correction(correction, p_sel, k)
    sel = {
        "schema": SELECTION_SCHEMA,
        "experiment": name,
        "generated": utcnow(),
        "metric": metric,
        "select_split": args.select_split or plan["select_split"] or "val",
        "report_split": args.report_split or plan["report_split"] or "test",
        "trials": k,
        "trial_ids": ids,
        "selected": args.selected,
        "correction": correction,
        "p_selection": p_sel,
        "p_selection_adjusted": p_adj,
        "confirmation": conf,
        "confirmed": confirmed,
    }
    write_json(os.path.join(expd, "selection.json"), sel)
    corr = ("no search" if correction == "not_applicable"
            else f"{correction} p {p_sel}→{p_adj}" if p_adj is not None
            else f"{correction} (no p available)")
    conf_note = f"; confirmed by {len(conf)}" if confirmed else ""
    print(f"selection frozen: selected={args.selected} K={k} "
          f"({sel['select_split']}→{sel['report_split']}; {corr}{conf_note})")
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
    corr = sel.get("correction")
    p_sel = sel.get("p_selection")
    p_adj = sel.get("p_selection_adjusted")
    if k > 1:
        if corr not in CORRECTIONS:
            problems.append(f"selection.json correction must be one of "
                            f"{CORRECTIONS} when K > 1 (got {corr!r})")
        if p_adj is not None and (not isinstance(p_adj, (int, float))
                                  or isinstance(p_adj, bool)
                                  or not 0.0 <= float(p_adj) <= 1.0):
            problems.append("selection.json p_selection_adjusted must be a "
                            "probability in [0, 1]")
        if isinstance(p_sel, (int, float)) and not isinstance(p_sel, bool) \
                and corr in CORRECTIONS:
            expect = apply_correction(corr, float(p_sel), k)
            if p_adj is None or abs(float(p_adj) - expect) > 1e-9:
                problems.append("selection.json p_selection_adjusted does not "
                                "match the stated correction of p_selection over K")
    elif corr not in (None, "not_applicable"):
        problems.append("selection.json correction must be 'not_applicable' "
                        "when K <= 1")
    conf = sel.get("confirmation")
    if k > 1:
        if not isinstance(conf, list) or not conf \
                or not all(isinstance(x, str) and x for x in conf):
            problems.append("selection.json needs a non-empty confirmation "
                            "when K > 1")
        else:
            reused = [c for c in conf if c in tids or c == sel.get("selected")]
            if reused:
                problems.append("selection.json confirmation run-id(s) must be "
                                "distinct from the trials and the selected run")
        if sel.get("confirmed") is not True:
            problems.append("selection.json confirmed must be true when K > 1")
    elif conf:
        problems.append("selection.json confirmation must be empty when K <= 1")
    return problems


def plan_warnings(expd):
    """Forking-path warnings: the recorded search outran the pre-registered plan.

    Pre-registration is stated, not enforced (ADR 0003 §5): trials beyond the
    plan, or a plan edited after the search began, are CONCERNS for the auditor
    — visible, but they never block the loop.
    """
    warnings = []
    ledger = load_ledger(expd)
    if not isinstance(ledger, dict):
        return warnings
    k = len(ledger_trial_ids(ledger))
    planned = ledger.get("planned")
    if isinstance(planned, int) and k > planned:
        warnings.append(f"{k} trials recorded but the pre-registered plan allows "
                        f"{planned} — forking path (CONCERNS)")
    plan = parse_search_plan(read_text(os.path.join(expd, "EXP.md")))
    if plan["planned"] is not None and isinstance(planned, int) \
            and plan["planned"] != planned:
        warnings.append(f"ledger planned={planned} disagrees with the EXP.md plan "
                        f"{plan['planned']} — the plan changed after the search began")
    return warnings


def cmd_check(args, ctx):
    root, expd, name = ctx
    for w in plan_warnings(expd):
        print(f"WARN: {w}", file=sys.stderr)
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
    ap.add_argument("--correction", default="sidak", choices=list(CORRECTIONS),
                    help="multiplicity correction over K (default: sidak)")
    ap.add_argument("--p", type=float, default=None,
                    help="candidate p (default: reuse evaluation.json's p_value)")
    ap.add_argument("--confirmation", default=None,
                    help="fresh confirmation run-id[,…] (required when K > 1)")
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
