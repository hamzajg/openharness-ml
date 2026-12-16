#!/usr/bin/env python3
"""oracle — experiment-loop state machine for openharness-ml.

Drives experiments/<exp>/LOOP.md (+ LOOP.state.json) through:

  FRAME → GATES → CONFIGURE → TRAIN → EVALUATE → RECORD → DECIDE

The agent is the loop; this skill is the deterministic oracle. It re-derives
state from disk on every call. It refuses to spend compute (TRAIN) until all
gating GATES.md entries are met or waived, and hard-stops on compute-budget
overrun.

Actions:
  next | status                     derive state, print next directive
  gate --gate=G1 --status=met|waived|failed [--evidence=..] [--waived-by=..] [--note=..]
  record --run=<run-id> [--note=..]
  decide --outcome=advance|iterate|escalate|stop --note=..
  block --note=.. | resume | reset --force
  finish [--outcome=advance|stop]

All actions take --exp <name> (or run inside experiments/<name>/) and
--repo-root (default: cwd). Exit 0 on success, 2 on usage/state errors.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

STATES = ["FRAME", "GATES", "CONFIGURE", "TRAIN", "EVALUATE", "RECORD", "DECIDE"]
DECISIONS = {"advance", "iterate", "escalate", "stop"}
GATE_STATUSES = {"met", "waived", "failed"}
VALID_BEFORE = {"frame", "configure", "train", "evaluate", "record", "decide"}
MAX_EVENTS = 200
# evaluation.json envelope (normative home: SELF/blocks/evaluation-contract.md;
# the numbers are filled by skills/evaluate.py).
EVAL_SCHEMA = "openharness.evaluation/1"
EVAL_VERDICTS = {"improved", "regressed", "within-noise", "incomparable", "undetermined"}
# selection artifacts (normative home: SELF/blocks/selection-contract.md;
# the ledger/record are written by skills/selection.py).
TRIALS_SCHEMA = "openharness.trials/1"
SELECTION_SCHEMA = "openharness.selection/1"
# robustness blocks (normative home: SELF/blocks/robustness-contract.md; the
# numbers are filled by skills/evaluate.py).
ROBUSTNESS_VERDICTS = {"ok", "below-floor", "undetermined", "not_applicable"}
SHIFT_VERDICTS = {"shifted", "stable"}
# reproduction artifact (normative home: SELF/blocks/reproducibility-contract.md;
# written by skills/reproduce.py).
REPRODUCTION_SCHEMA = "openharness.reproduction/1"
# per-run compute cost record (normative home: docs/adr/0006-compute-budget-enforcement.md;
# written by oracle.py record from --cost and metrics.json).
COST_SCHEMA = "openharness.cost/1"
COST_UNITS = ("gpu-hours", "cpu-hours")  # reportable units; "runs" is implicit


# ---------- parsing helpers ----------

def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def exp_dir(args):
    root = os.path.abspath(args.repo_root)
    name = args.exp
    if not name:
        # allow running from inside experiments/<name>
        cwd = os.path.abspath(os.getcwd())
        parts = cwd.split(os.sep)
        if "experiments" in parts:
            i = parts.index("experiments")
            if i + 1 < len(parts):
                name = parts[i + 1]
                root = os.sep.join(parts[:i]) or os.sep
    if not name:
        return None, "no experiment name (--exp or cwd inside experiments/<name>)"
    d = os.path.join(root, "experiments", name)
    if not os.path.isdir(d):
        return None, f"experiment dir not found: {d}"
    return (root, d, name), None


def read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def has_placeholders(text):
    return "<<" in text and ">>" in text


def parse_gates(gates_md):
    """Parse GATES.md -> {gid: {title, fields}}."""
    gates = {}
    current = None
    for line in gates_md.splitlines():
        m = re.match(r"^##\s+G(\d+)\s*[—–-]\s+(.*)$", line)
        if m:
            current = f"G{m.group(1)}"
            gates[current] = {"title": m.group(2).strip(), "fields": {}}
            continue
        if current and line.strip().startswith("- "):
            fm = re.match(r"^-\s*([A-Za-z]+):\s*(.*)$", line.strip())
            if fm:
                gates[current]["fields"][fm.group(1).lower()] = fm.group(2).strip()
    return gates


def _budget_section(exp_md):
    """The text of `## Compute budget`, or '' (budget-contract.md)."""
    m = re.search(r"##\s+Compute budget(.*?)(?=\n##\s|\Z)", exp_md, re.DOTALL)
    return m.group(1) if m else ""


_UNIT_RE = (r"(\d+(?:\.\d+)?)\s*"
            r"(gpu-hours|cpu-hours|gpu_hours|cpu_hours|runs?|iterations?)")


def _unit_key(unit):
    return ("runs" if unit.startswith("run") or unit.startswith("iter")
            else unit.replace("_", "-"))


def _unit_pairs(text):
    """`<amount> <unit>` pairs in `text` -> {canonical-unit: amount}."""
    return {_unit_key(u): float(a) for a, u in re.findall(_UNIT_RE, text)}


def parse_budget(exp_md):
    """Extract compute budget from EXP.md -> {unit: amount} or None."""
    bm = re.search(r"-?\s*Budget:\s*([^\n]+)", _budget_section(exp_md))
    if not bm:
        return None
    return _unit_pairs(bm.group(1).lower()) or None


def parse_estimate(exp_md):
    """The `Estimated cost per run` -> {unit: amount} or {} (ADR 0006 §5)."""
    m = re.search(r"Est(?:imated)?\s+cost\s+per\s+run\s*:\s*([^\n]+)",
                  _budget_section(exp_md), re.IGNORECASE)
    if not m:
        return {}
    text = m.group(1).lower()
    if "<<" in text or ">>" in text:
        return {}
    return _unit_pairs(text)


def parse_waiver(exp_md):
    """A recorded `Waiver:` reason in ## Compute budget, or None (ADR 0006 §5)."""
    m = re.search(r"(?im)^-\s*Waiver\s*:\s*(.+)$", _budget_section(exp_md))
    if not m:
        return None
    val = m.group(1).strip()
    if not val or "<<" in val or ">>" in val or val.lower() in ("none", "n/a"):
        return None
    return val


def validate_cost(reported):
    """Validate a `--cost` object -> ({unit: amount}, None) or (None, error).

    Only known units are accepted, every value is a number `>= 0`, and `runs`
    is implicit (one per recorded run) and may not be passed — an unknown unit
    or a negative is a usage error, never a silently-ignored key
    (ADR 0006 §2).
    """
    if reported is None:
        return {}, None
    if not isinstance(reported, dict):
        return None, "--cost must be a JSON object"
    units = {}
    for key, val in reported.items():
        if key == "runs":
            return None, "'runs' is implicit (one per recorded run) and must not be passed"
        if key not in COST_UNITS:
            return None, (f"unknown cost unit '{key}' "
                          f"(known: runs, {', '.join(COST_UNITS)})")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None, f"cost for '{key}' must be a number"
        if val < 0:
            return None, f"cost for '{key}' must be >= 0"
        units[key] = float(val)
    return units, None


def read_wall_seconds(expd, run_id):
    """A run's recorded wall time (metrics.json `_wall_seconds`), or None."""
    metrics = read_json(os.path.join(expd, "runs", run_id, "metrics.json"))
    if isinstance(metrics, dict):
        v = metrics.get("_wall_seconds")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
    return None


def record_cost(expd, run_id, units, wall_seconds):
    """Write `runs/<run-id>/cost.json` (schema openharness.cost/1, ADR 0006 §1).

    `units.runs` is always 1; a run recorded without a reported unit is
    `report: unreported` — an explicit "not reported", never a silent zero.
    """
    doc = {
        "schema": COST_SCHEMA,
        "run_id": run_id,
        "units": dict(units, runs=1),
        "wall_seconds": wall_seconds,
        "report": "reported" if units else "unreported",
    }
    path = os.path.join(expd, "runs", run_id, "cost.json")
    with open(path, "w") as f:
        json.dump(doc, f, indent=2, sort_keys=True)
        f.write("\n")
    return doc


def derive_ledger(expd, state):
    """The compute ledger derived from the recorded runs' cost.json (ADR 0006 §3).

    `runs` = the number of recorded runs; gpu-hours/cpu-hours = the sum of
    those units across the recorded runs' cost records. One source of truth,
    derived from the run directories — never hand-maintained.
    """
    ledger = {"runs": 0.0, "gpu-hours": 0.0, "cpu-hours": 0.0}
    for r in state.get("runs", []):
        rid = r.get("run_id")
        if not rid:
            continue
        ledger["runs"] += 1
        doc = read_json(os.path.join(expd, "runs", rid, "cost.json"))
        units = (doc or {}).get("units") or {}
        for u in COST_UNITS:
            v = units.get(u)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                ledger[u] += v
    return ledger


def load_state(expd):
    path = os.path.join(expd, "LOOP.state.json")
    if os.path.isfile(path):
        try:
            with open(path) as f:
                return json.load(f)
        except json.JSONDecodeError:
            pass
    return {
        "experiment": os.path.basename(expd),
        "status": "running",
        "state": "FRAME",
        "iteration": 0,
        "compute_used": {"runs": 0, "gpu-hours": 0.0, "cpu-hours": 0.0},
        "budget": None,
        "runs": [],
        "gates": {},
        "decision": None,
        "blocked": None,
        "events": [],
    }


def save_state(expd, state):
    state["events"] = state.get("events", [])[-MAX_EVENTS:]
    state["updated"] = utcnow()
    tmp = os.path.join(expd, "LOOP.state.json.tmp")
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, os.path.join(expd, "LOOP.state.json"))
    render_loop_md(expd, state)


def render_loop_md(expd, state):
    lines = [
        "# LOOP — " + state.get("experiment", "?"),
        "",
        "> Generated by oracle.py — do not edit.",
        "",
        f"Status: {state.get('status', 'running')}",
        f"State: {state.get('state', 'FRAME')}",
        f"Iteration: {state.get('iteration', 0)}",
        "Compute used: " + json.dumps(state.get("compute_used", {}), sort_keys=True),
    ]
    if state.get("decision"):
        d = state["decision"]
        lines.append(f"Decision: {d.get('outcome')} — {d.get('note', '')}")
    if state.get("blocked"):
        lines.append(f"Blocked: {state['blocked']}")
    lines += ["", "## Runs", "", "| Run | State | Note | Updated |", "|---|---|---|---|"]
    for r in state.get("runs", []):
        lines.append(f"| {r.get('run_id')} | {r.get('state', '?')} | {r.get('note', '')} | {r.get('updated', '')} |")
    lines += ["", "## Gates", "", "| Gate | Status | Evidence | Updated |", "|---|---|---|---|"]
    for gid, g in sorted(state.get("gates", {}).items()):
        lines.append(f"| {gid} | {g.get('status', 'pending')} | {g.get('evidence', '')} | {g.get('updated', '')} |")
    lines += ["", "## Events", ""]
    for e in state.get("events", [])[-50:]:
        lines.append(f"- {e}")
    lines.append("")
    with open(os.path.join(expd, "LOOP.md"), "w") as f:
        f.write("\n".join(lines))


def event(state, msg):
    state.setdefault("events", []).append(f"{utcnow()} {msg}")


# ---------- disk-derived facts ----------

def scan_runs(expd):
    """Return {run_id: {'configured': bool, 'completed': bool, 'status': str}}."""
    runs_dir = os.path.join(expd, "runs")
    out = {}
    if not os.path.isdir(runs_dir):
        return out
    for name in sorted(os.listdir(runs_dir)):
        rd = os.path.join(runs_dir, name)
        if not os.path.isdir(rd):
            continue
        manifest_path = os.path.join(rd, "manifest.json")
        entry = {"configured": os.path.isfile(os.path.join(rd, "config.yaml")),
                 "completed": os.path.isfile(manifest_path),
                 "status": None}
        if entry["completed"]:
            try:
                with open(manifest_path) as f:
                    entry["status"] = json.load(f).get("status")
            except json.JSONDecodeError:
                entry["status"] = "UNVERIFIED"
        out[name] = entry
    return out


def frame_ready(expd):
    exp_md = read_text(os.path.join(expd, "EXP.md"))
    if not exp_md:
        return False, "EXP.md missing"
    if has_placeholders(exp_md):
        return False, "EXP.md still has <<...>> placeholders"
    if not re.search(r"##\s+Compute budget", exp_md):
        return False, "EXP.md missing '## Compute budget' section"
    if not parse_budget(exp_md):
        return False, "EXP.md compute budget has no parseable amount (e.g. '8 gpu-hours' or '20 runs')"
    return True, "EXP.md complete"


def evaluation_ready(expd):
    """True when evaluation.json is a valid, non-stub evaluation record.

    Validates the envelope only — schema, a non-empty baseline/candidate
    set, and ≥1 comparison carrying a metric and a verdict. `evaluate.py`
    fills the numbers; `SELF/blocks/evaluation-contract.md` is normative.
    """
    path = os.path.join(expd, "evaluation.json")
    try:
        with open(path) as f:
            ev = json.load(f)
    except FileNotFoundError:
        return False, "evaluation.json missing"
    except json.JSONDecodeError as e:
        return False, f"evaluation.json does not parse: {e}"
    if not isinstance(ev, dict):
        return False, "evaluation.json is not a JSON object"
    if ev.get("schema") != EVAL_SCHEMA:
        return False, f"evaluation.json schema must be {EVAL_SCHEMA}"
    if not isinstance(ev.get("experiment"), str) or not ev["experiment"]:
        return False, "evaluation.json needs an experiment name"
    for key in ("baseline", "candidates"):
        v = ev.get(key)
        if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
            return False, f"evaluation.json {key} must be a non-empty list of run-ids"
    comps = ev.get("comparisons")
    if not isinstance(comps, list) or not comps:
        return False, "evaluation.json comparisons must be a non-empty list"
    for c in comps:
        if not isinstance(c, dict) or not c.get("metric"):
            return False, "each comparison needs a metric"
        if c.get("verdict") not in EVAL_VERDICTS:
            return False, f"comparison verdict must be one of {sorted(EVAL_VERDICTS)}"
    return True, "evaluation.json present and valid"


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def selection_ready(expd):
    """True when the search is recorded, or not applicable (K <= 1).

    K is the trial count from the append-only ledger (`trials.json`). When a
    search happened (K > 1) a valid `selection.json` is required; a
    missing/stub record is a violation (selection-contract.md). For K > 1 the
    record must also carry a non-empty `confirmation` whose run-ids are
    distinct from the trials/selected run and resolve to COMPLETE runs on
    disk. Validates the envelope only — the correction is filled by
    skills/selection.py.
    """
    ledger = read_json(os.path.join(expd, "trials.json"))
    trial_ids = []
    if isinstance(ledger, dict) and isinstance(ledger.get("trials"), list):
        trial_ids = [t.get("run_id") for t in ledger["trials"] if isinstance(t, dict)]
    k = len(trial_ids)
    path = os.path.join(expd, "selection.json")
    sel = read_json(path)
    if sel is None:
        if os.path.isfile(path):
            return False, "selection.json does not parse"
        if k > 1:
            return False, (f"selection.json missing while K={k} trials are "
                           "recorded — a search requires a selection record")
        return True, "selection not applicable (no search recorded)"
    if not isinstance(sel, dict):
        return False, "selection.json is not a JSON object"
    if sel.get("schema") != SELECTION_SCHEMA:
        return False, f"selection.json schema must be {SELECTION_SCHEMA}"
    if not isinstance(sel.get("experiment"), str) or not sel["experiment"]:
        return False, "selection.json needs an experiment name"
    if not (isinstance(sel.get("selected"), str) and sel["selected"]):
        return False, "selection.json needs a selected run-id"
    tids = sel.get("trial_ids")
    if not isinstance(tids, list) or not all(isinstance(x, str) and x for x in tids):
        return False, "selection.json trial_ids must be a list of run-ids"
    if sel.get("trials") != len(tids):
        return False, "selection.json trials must equal len(trial_ids)"
    if sel.get("selected") not in tids:
        return False, "selection.json selected run-id is not in trial_ids"
    if k and tids and sorted(tids) != sorted(x for x in trial_ids if x):
        return False, "selection.json trial_ids disagree with the ledger"
    if k > 1:
        conf = sel.get("confirmation")
        if not isinstance(conf, list) or not conf \
                or not all(isinstance(x, str) and x for x in conf):
            return False, "selection.json needs a non-empty confirmation when K > 1"
        if sel.get("confirmed") is not True:
            return False, "selection.json confirmed must be true when K > 1"
        reused = [c for c in conf if c in tids or c == sel["selected"]]
        if reused:
            return False, ("selection.json confirmation must be distinct from "
                           "the trials and the selected run")
        disk = scan_runs(expd)
        for c in conf:
            if c not in disk or not disk[c].get("completed"):
                return False, f"confirmation run {c} is not a COMPLETE run on disk"
    return True, "selection present and valid"


def _not_applicable(block):
    """True when `block` is a recorded `{"not_applicable": "<reason>"}`."""
    return (isinstance(block, dict)
            and isinstance(block.get("not_applicable"), str)
            and block["not_applicable"].strip() != "")


def robustness_ready(expd):
    """True when a declared robustness plan is recorded, or not applicable.

    When `EXP.md` declares a `## Robustness` section, `evaluation.json` must
    carry a `robustness.worst_group` with a verdict and a `shift` block with a
    verdict (`shifted | stable`) — or an explicit `not_applicable` reason for
    either (absence is a recorded fact, never a silent gap). Absent a declared
    plan the guard is a no-op (robustness-contract.md §4-§5).
    """
    exp_md = read_text(os.path.join(expd, "EXP.md"))
    if not re.search(r"^##\s+Robustness\b", exp_md, re.MULTILINE):
        return True, "robustness not declared (no '## Robustness' section)"
    ev = read_json(os.path.join(expd, "evaluation.json"))
    if ev is None:
        return False, ("evaluation.json missing or unparseable while a "
                       "'## Robustness' plan is declared")
    rob = ev.get("robustness")
    if not _not_applicable(rob):
        wg = rob.get("worst_group") if isinstance(rob, dict) else None
        if not isinstance(wg, dict):
            return False, ("evaluation.json needs robustness.worst_group while a "
                           "'## Robustness' plan is declared (robustness-contract.md)")
        if wg.get("verdict") not in ROBUSTNESS_VERDICTS:
            return False, (f"robustness.worst_group.verdict must be one of "
                           f"{sorted(ROBUSTNESS_VERDICTS)} (robustness-contract.md)")
    shift = ev.get("shift")
    if not _not_applicable(shift):
        if not isinstance(shift, dict):
            return False, ("evaluation.json needs a shift block while a "
                           "'## Robustness' plan is declared (robustness-contract.md)")
        if shift.get("verdict") not in SHIFT_VERDICTS:
            return False, (f"shift.verdict must be one of {sorted(SHIFT_VERDICTS)} "
                           "or a not_applicable reason (robustness-contract.md)")
    return True, "robustness plan recorded"


def reproducibility_plan(expd):
    """True when `EXP.md` declares a `## Reproducibility` plan with `Reproduce: yes`.

    `Reproduce: no` (or "none"), an unfilled `<<...>>` placeholder, and an
    absent section all record the gap without gating (reproducibility-contract.md).
    """
    exp_md = read_text(os.path.join(expd, "EXP.md"))
    m = re.search(r"^##\s+Reproducibility\b(.*?)(?=^##\s|\Z)", exp_md,
                  re.DOTALL | re.MULTILINE)
    if not m:
        return False
    val = re.search(r"Reproduce\s*:\s*(.+)", m.group(1), re.IGNORECASE)
    if not val:
        return False
    raw = val.group(1).strip().lower()
    if "<<" in raw or ">>" in raw:
        return False
    return raw.startswith("yes")


def reproducibility_ready(expd):
    """True when a declared `Reproduce: yes` plan is satisfied, or not applicable.

    When `EXP.md` declares a `## Reproducibility` plan with `Reproduce: yes`,
    a run under `experiments/<exp>/runs/` must carry a `reproduction.json`
    (schema `openharness.reproduction/1`) whose `verdict` is `reproduced` — or
    an explicit `not_applicable` reason (absence is a recorded fact, never a
    silent gap). Absent a declared plan, or `Reproduce: no`, the guard is a
    no-op (reproducibility-contract.md).
    """
    if not reproducibility_plan(expd):
        return True, "reproduction not required (no 'Reproduce: yes' plan)"
    runs_dir = os.path.join(expd, "runs")
    recorded = False
    for name in (sorted(os.listdir(runs_dir)) if os.path.isdir(runs_dir) else []):
        doc = read_json(os.path.join(runs_dir, name, "reproduction.json"))
        if doc is None:
            continue
        recorded = True
        if _not_applicable(doc):
            return True, "reproduction not applicable (recorded reason)"
        if doc.get("verdict") == "reproduced":
            return True, f"reproduction reproduced ({name})"
    if not recorded:
        return False, ("a 'Reproduce: yes' plan is declared but no reproduction.json "
                       "is recorded (reproducibility-contract.md)")
    return False, ("every recorded reproduction.json is deviated/incomparable; a "
                   "'reproduced' verdict is required (reproducibility-contract.md)")


def budget_ready(expd, state):
    """False when a declared unit is at/over its cap and no waiver is recorded.

    The ledger is re-derived from the recorded runs' `cost.json` (one source of
    truth); a `Waiver:` reason in `EXP.md ## Compute budget` makes an overrun a
    recorded fact, so the guard passes (budget-contract.md, ADR 0006 §5). Absent
    a declared budget the guard is a no-op.
    """
    budget = parse_budget(read_text(os.path.join(expd, "EXP.md"))) or {}
    if not budget:
        return True, "no compute budget declared"
    spent = derive_ledger(expd, state)
    over = sorted(u for u, cap in budget.items() if cap and spent.get(u, 0.0) >= cap)
    if not over:
        return True, "compute budget within cap"
    waiver = parse_waiver(read_text(os.path.join(expd, "EXP.md")))
    if waiver:
        return True, f"over budget ({', '.join(over)}) with a recorded waiver"
    return False, (f"compute budget exceeded ({', '.join(over)}) with no recorded "
                   "waiver (budget-contract.md)")


def gate_blockers(state, gates, upto_state):
    """Blocking gates declared Before: <upto_state> (or 'frame') not yet met."""
    blockers = []
    for gid, g in gates.items():
        f = g["fields"]
        before = f.get("before", "").lower()
        # an invalid Before value blocks every phase until fixed (gates.md)
        if before and before not in VALID_BEFORE:
            blockers.append((gid, f"{g['title']} — invalid Before: '{before}'"))
            continue
        blocking = f.get("blocking", "yes").lower() != "no"
        if not blocking:
            continue
        # 'frame' gates block leaving FRAME; named-state gates block entering it
        target = "frame" if before in ("", "frame") else before
        recorded = state.get("gates", {}).get(gid, {}).get("status", "pending")
        if recorded in ("pending", "failed") and target == upto_state:
            blockers.append((gid, g["title"]))
    return blockers


def budget_exceeded(state, estimate=None):
    """The unit at or over its cap — projected by `estimate` when declared.

    Absent an estimate the hard-stop stands (`used >= limit`); with a declared
    `Estimated cost per run` the guard tightens to `used + estimate > limit`,
    so a single run projected to blow the cap is not started (ADR 0006 §5).
    """
    budget = state.get("budget") or {}
    used = state.get("compute_used", {})
    for unit, limit in budget.items():
        if not limit:
            continue
        spent = used.get(unit, 0)
        if estimate:
            if spent + estimate.get(unit, 0) > limit:
                return unit
        elif spent >= limit:
            return unit
    return None


# ---------- decisions ----------

def derive(expd, state, gates, disk_runs, mutate=False):
    """Return (directive, new_state_name or None)."""
    st = state.get("state", "FRAME")
    idx = STATES.index(st) if st in STATES else 0

    if st == "FRAME":
        ok, why = frame_ready(expd)
        if not ok:
            return f"FRAME: {why} — complete experiments/{state.get('experiment')}/EXP.md", None
        state["budget"] = parse_budget(read_text(os.path.join(expd, "EXP.md")))
        blockers = gate_blockers(state, gates, "frame")
        if blockers:
            return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before framing completes", None
        return "GATES: all preconditions declared — resolve GATES.md entries", "GATES"

    if st == "GATES":
        # entering CONFIGURE requires Before:configure gates; frame gates already checked
        blockers = gate_blockers(state, gates, "configure")
        if blockers:
            return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve via `oracle.py gate`", None
        pending = [gid for gid, g in gates.items()
                   if state.get("gates", {}).get(gid, {}).get("status", "pending") == "pending"]
        if pending:
            return f"GATES: still pending {', '.join(pending)} (advisory or later-phase) — may proceed", "CONFIGURE"
        return "CONFIGURE: produce runs/<run-id>/config.yaml (or a tune plan)", "CONFIGURE"

    if st == "CONFIGURE":
        blockers = gate_blockers(state, gates, "train")
        if blockers:
            return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before spending compute", None
        exceeded = budget_exceeded(state, parse_estimate(read_text(os.path.join(expd, "EXP.md"))))
        if exceeded:
            return f"STOP: compute budget would be exceeded ({exceeded}) — record `decide --outcome=stop` or raise budget in EXP.md", None
        configured = [r for r, d in disk_runs.items() if d["configured"] and not d["completed"]]
        peak = [r for r, d in disk_runs.items()
                if d["completed"] and r not in state.get("evaluated", [])]
        if configured:
            return f"TRAIN: run experiments/{state.get('experiment')}/runs/{configured[0]} via run_experiment.py", "TRAIN"
        if peak:
            return f"TRAIN: run {peak[0]} completed while in CONFIGURE — re-enter TRAIN to evaluate", "TRAIN"
        return "CONFIGURE: no pending run config — write runs/<run-id>/config.yaml or run /tune", None

    if st == "TRAIN":
        completed = [r for r, d in disk_runs.items() if d["completed"]]
        peak = [r for r in completed
                if r not in state.get("evaluated", [])]
        if peak:
            r = peak[0]
            status = disk_runs[r]["status"]
            warn = f" (status={status} — UNVERIFIED runs cannot support claims)" if status == "UNVERIFIED" else ""
            blockers = gate_blockers(state, gates, "evaluate")
            if blockers:
                return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before evaluation", None
            state.setdefault("evaluated", []).append(r)
            return f"EVALUATE: run {r} finished{warn} — compare vs baseline, write EVALUATION.md", "EVALUATE"
        pending = [r for r, d in disk_runs.items() if d["configured"] and not d["completed"]]
        if pending:
            exceeded = budget_exceeded(state, parse_estimate(read_text(os.path.join(expd, "EXP.md"))))
            if exceeded:
                return f"STOP: compute budget would be exceeded ({exceeded})", None
            blockers = gate_blockers(state, gates, "train")
            if blockers:
                return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before spending compute", None
            return f"TRAIN: run experiments/{state.get('experiment')}/runs/{pending[0]} via run_experiment.py", None
        return "CONFIGURE: no run in flight — back to CONFIGURE", "CONFIGURE"

    if st == "EVALUATE":
        blockers = gate_blockers(state, gates, "record")
        if blockers:
            return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before recording", None
        eval_path = os.path.join(expd, "EVALUATION.md")
        eval_text = read_text(eval_path)
        completed_ids = {r for r, d in disk_runs.items() if d["completed"]}
        # EVALUATION.md must cite every completed run-id (evidence-bundle rule)
        uncited = sorted(r for r in completed_ids if r not in eval_text)
        if os.path.isfile(eval_path) and os.path.getsize(eval_path) > 0 and not uncited:
            ok, why = evaluation_ready(expd)
            if not ok:
                return (f"EVALUATE: {why} — write a valid evaluation.json "
                        f"(`/eval` produces it)", None)
            return "RECORD: EVALUATION.md cites all runs — register via track.py and `oracle.py record`", "RECORD"
        missing = ", ".join(uncited) if uncited else "EVALUATION.md"
        return f"EVALUATE: cite run(s) {missing} in EVALUATION.md (`compare.py`, `/eval`) — every claim needs a run-id", None

    if st == "RECORD":
        blockers = gate_blockers(state, gates, "decide")
        if blockers:
            return "GATE: " + "; ".join(f"{g} ({t})" for g, t in blockers) + " — resolve before DECIDE", None
        completed = {r for r, d in disk_runs.items() if d["completed"]}
        recorded = {x.get("run_id") for x in state.get("runs", [])}
        missing = completed - recorded
        if missing:
            return f"RECORD: unrecorded run(s): {', '.join(sorted(missing))} — `oracle.py record --run=<id>`", None
        return "DECIDE: all runs recorded — `oracle.py decide --outcome=advance|iterate|escalate|stop`", "DECIDE"

    if st == "DECIDE":
        dec = state.get("decision")
        if dec and dec.get("outcome") in DECISIONS:
            out = dec["outcome"]
            if out == "iterate":
                state["iteration"] = state.get("iteration", 0) + 1
                state["decision"] = None
                event(state, f"iterate → iteration {state['iteration']}")
                return "CONFIGURE: next config within remaining budget", "CONFIGURE"
            if out == "advance":
                return "DONE-CANDIDATE: criteria met — `/eval` finalize, auditor review, then `oracle.py finish`", None
            if out == "escalate":
                return "BLOCKED: escalated to human — resolve then `oracle.py resume`", None
            if out == "stop":
                return "STOPPED: experiment stopped — `oracle.py finish --outcome=stop` to close", None
        return "DECIDE: record outcome via `oracle.py decide --outcome=... --note=...`", None

    return f"UNKNOWN state {st}", None


def transition(expd, state, new_state, directive):
    if new_state and new_state != state.get("state"):
        event(state, f"{state.get('state')} → {new_state}")
        state["state"] = new_state
    event(state, f"next: {directive}")
    return directive


# ---------- actions ----------

def cmd_next(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    gates_md = read_text(os.path.join(expd, "GATES.md"))
    gates = parse_gates(gates_md)
    for gid, g in gates.items():
        state.setdefault("gates", {}).setdefault(gid, {"status": "pending"})
        state["gates"][gid].setdefault("title", g["title"])
    disk_runs = scan_runs(expd)
    directive, nxt = derive(expd, state, gates, disk_runs)
    if nxt and nxt != state.get("state"):
        event(state, f"{state.get('state')} → {nxt}")
        state["state"] = nxt
    event(state, f"next: {directive}")
    save_state(expd, state)
    print(f"[{name}] state={state.get('state')} iter={state.get('iteration')} status={state.get('status')}")
    print(directive)
    return 0


def cmd_status(args, ctx):
    import copy
    root, expd, name = ctx
    state = load_state(expd)
    gates_md = read_text(os.path.join(expd, "GATES.md"))
    gates = parse_gates(gates_md)
    disk_runs = scan_runs(expd)
    saved = copy.deepcopy(state)
    directive, _ = derive(expd, state, gates, disk_runs)
    state.clear(); state.update(saved)  # derive may mutate; restore
    print(f"[{name}] state={state.get('state')} iter={state.get('iteration')} status={state.get('status')}")
    print(f"compute_used={json.dumps(state.get('compute_used', {}), sort_keys=True)} budget={json.dumps(state.get('budget'))}")
    print(f"runs_on_disk={len(disk_runs)} recorded={len(state.get('runs', []))}")
    print(directive)
    return 0


def cmd_gate(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    gid = args.gate.upper()
    gates_md = read_text(os.path.join(expd, "GATES.md"))
    gates = parse_gates(gates_md)
    if gid not in gates:
        print(f"error: gate {gid} not defined in GATES.md", file=sys.stderr)
        return 2
    status = args.status
    if status == "met":
        if not args.evidence:
            print("error: --status=met requires --evidence", file=sys.stderr)
            return 2
        check = gates[gid]["fields"].get("check", "")
        if check.startswith("file:"):
            target = check[5:]
            # resolve <<...>> placeholders left in template as unverifiable
            if "<<" in target:
                print(f"error: gate check path still templated: {target}", file=sys.stderr)
                return 2
            path = os.path.join(root, target)
            if not os.path.exists(path):
                print(f"error: file check failed — not found: {path}", file=sys.stderr)
                return 2
            # artifact files must not retain placeholders
            if os.path.isfile(path) and has_placeholders(read_text(path)):
                print(f"error: {target} still contains <<...>> placeholders", file=sys.stderr)
                return 2
        elif check.startswith("section:"):
            spec = check[8:]
            path, _, heading = spec.partition("#")
            fpath = os.path.join(root, path)
            if not os.path.isfile(fpath):
                print(f"error: section check file missing: {fpath}", file=sys.stderr)
                return 2
            text = read_text(fpath)
            if heading and f"## {heading}" not in text and heading not in text:
                print(f"error: section '{heading}' not found in {path}", file=sys.stderr)
                return 2
    elif status == "waived":
        if not args.waived_by or not args.note:
            print("error: --status=waived requires --waived-by and --note (human only)", file=sys.stderr)
            return 2
    elif status == "failed":
        if not args.note:
            print("error: --status=failed requires --note", file=sys.stderr)
            return 2
    state.setdefault("gates", {}).setdefault(gid, {})
    state["gates"][gid].update({
        "status": status,
        "evidence": args.evidence or (f"waived-by:{args.waived_by}" if args.waived_by else ""),
        "note": args.note or "",
        "updated": utcnow(),
    })
    state["gates"][gid]["title"] = gates[gid]["title"]
    event(state, f"gate {gid} {status}: {args.evidence or args.note or ''}")
    save_state(expd, state)
    print(f"{gid} → {status}")
    return 0


def cmd_record(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    run_id = args.run
    disk = scan_runs(expd)
    if run_id not in disk:
        print(f"error: run not found under runs/: {run_id}", file=sys.stderr)
        return 2
    if not disk[run_id]["completed"]:
        print(f"error: run {run_id} has no manifest.json — not finished", file=sys.stderr)
        return 2
    units, err = validate_cost(args.cost)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    for r in state.get("runs", []):
        if r.get("run_id") == run_id:
            print(f"run {run_id} already recorded")
            return 0
    record_cost(expd, run_id, units, read_wall_seconds(expd, run_id))
    state.setdefault("runs", []).append({
        "run_id": run_id,
        "state": disk[run_id]["status"] or "UNKNOWN",
        "note": args.note or "",
        "updated": utcnow(),
    })
    state["compute_used"] = derive_ledger(expd, state)
    event(state, f"record run {run_id} ({disk[run_id]['status']})")
    save_state(expd, state)
    print(f"recorded {run_id}")
    return 0


def cmd_decide(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    if args.outcome not in DECISIONS:
        print(f"error: outcome must be one of {sorted(DECISIONS)}", file=sys.stderr)
        return 2
    if not args.note:
        print("error: --note required", file=sys.stderr)
        return 2
    if args.outcome == "advance":
        ok, why = selection_ready(expd)
        if not ok:
            print(f"error: advance requires a valid selection.json ({why}) "
                  "— selection-contract.md", file=sys.stderr)
            return 2
        ok, why = robustness_ready(expd)
        if not ok:
            print(f"error: advance requires the declared robustness plan "
                  f"recorded ({why}) — robustness-contract.md", file=sys.stderr)
            return 2
        ok, why = reproducibility_ready(expd)
        if not ok:
            print(f"error: advance requires the declared reproduction "
                  f"recorded ({why}) — reproducibility-contract.md", file=sys.stderr)
            return 2
        ok, why = budget_ready(expd, state)
        if not ok:
            print(f"error: advance requires the compute budget within cap ({why}) "
                  "— budget-contract.md", file=sys.stderr)
            return 2
    state["decision"] = {"outcome": args.outcome, "note": args.note, "updated": utcnow()}
    event(state, f"decide: {args.outcome} — {args.note}")
    save_state(expd, state)
    print(f"decision recorded: {args.outcome}")
    return 0


def cmd_block(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    state["status"] = "blocked"
    state["blocked"] = args.note
    event(state, f"block: {args.note}")
    save_state(expd, state)
    print("loop blocked")
    return 0


def cmd_resume(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    state["status"] = "running"
    state["blocked"] = None
    event(state, "resume")
    save_state(expd, state)
    print("loop resumed")
    return 0


def cmd_reset(args, ctx):
    root, expd, name = ctx
    if not args.force:
        print("error: reset requires --force", file=sys.stderr)
        return 2
    state = load_state(expd)
    fresh = {
        "experiment": state.get("experiment", name),
        "status": "running", "state": "FRAME", "iteration": 0,
        "compute_used": {"runs": 0, "gpu-hours": 0.0, "cpu-hours": 0.0},
        "budget": None, "runs": [], "gates": {}, "decision": None,
        "blocked": None, "events": state.get("events", [])[-10:] + [f"{utcnow()} reset --force"],
    }
    save_state(expd, fresh)
    print("loop reset to FRAME")
    return 0


def cmd_finish(args, ctx):
    root, expd, name = ctx
    state = load_state(expd)
    exp_md = read_text(os.path.join(expd, "EXP.md"))
    eval_md = os.path.join(expd, "EVALUATION.md")
    audit_md = os.path.join(expd, "AUDIT.md")
    problems = []
    if not os.path.isfile(eval_md) or os.path.getsize(eval_md) == 0:
        problems.append("EVALUATION.md missing or empty")
    audit = read_text(audit_md)
    audit_verdict = None
    # A filled verdict is a line `AUDIT: <verdict>` with nothing after it; the
    # template line `AUDIT: PASS | CONCERNS | BLOCK` is NOT a verdict
    # (audit-verdicts.md).
    m = re.search(r"(?m)^\s*AUDIT:\s*(PASS|CONCERNS|BLOCK)\s*$", audit)
    if m:
        audit_verdict = m.group(1)
    override = re.search(r"(?i)audit override", exp_md)
    if audit_verdict == "BLOCK" and not override:
        problems.append("AUDIT.md verdict is BLOCK without documented override in EXP.md")
    if audit_verdict is None and not override:
        problems.append("AUDIT.md missing a filled verdict (PASS|CONCERNS|BLOCK) and no override in EXP.md")
    dec = state.get("decision") or {}
    outcome = args.outcome or dec.get("outcome")
    if outcome not in ("advance", "stop"):
        problems.append("no advance/stop decision recorded — run `oracle.py decide`")
    verified_claims = [r for r in state.get("runs", []) if r.get("state") == "COMPLETE"]
    unverified = [r for r in state.get("runs", []) if r.get("state") == "UNVERIFIED"]
    if unverified:
        # unverified runs may exist but cannot be the sole support of claims;
        # surface as a warning, not a hard fail
        print(f"warning: {len(unverified)} UNVERIFIED run(s) present: "
              f"{[r['run_id'] for r in unverified]}")
    if outcome == "advance" and not verified_claims:
        problems.append("advance requires ≥1 VERIFIED run supporting the claim")
    if outcome == "advance":
        ok, why = evaluation_ready(expd)
        if not ok:
            problems.append(f"advance requires a valid evaluation.json ({why}) "
                            "— evaluation-contract.md")
        ok, why = selection_ready(expd)
        if not ok:
            problems.append(f"advance requires a valid selection.json ({why}) "
                            "— selection-contract.md")
        ok, why = robustness_ready(expd)
        if not ok:
            problems.append(f"advance requires the declared robustness plan "
                            f"recorded ({why}) — robustness-contract.md")
        ok, why = reproducibility_ready(expd)
        if not ok:
            problems.append(f"advance requires the declared reproduction "
                            f"recorded ({why}) — reproducibility-contract.md")
        ok, why = budget_ready(expd, state)
        if not ok:
            problems.append(f"advance requires the compute budget within cap "
                            f"({why}) — budget-contract.md")
    if problems:
        for p in problems:
            print(f"cannot finish: {p}", file=sys.stderr)
        return 2
    state["status"] = "done"
    state["outcome"] = outcome
    event(state, f"finish ({outcome})")
    save_state(expd, state)
    print(f"experiment {name} finished (outcome={outcome}, "
          f"{len(verified_claims)} verified run(s))")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", default=None, help="experiment name")
    ap.add_argument("--repo-root", default=".", help="repo root (default: cwd)")
    sub = ap.add_subparsers(dest="action", required=True)

    sub.add_parser("next", help="derive state and print next directive")
    sub.add_parser("status", help="orientation without mutating")

    p = sub.add_parser("gate", help="record a gate status")
    p.add_argument("--gate", required=True)
    p.add_argument("--status", required=True, choices=sorted(GATE_STATUSES))
    p.add_argument("--evidence", default=None)
    p.add_argument("--waived-by", default=None)
    p.add_argument("--note", default=None)

    p = sub.add_parser("record", help="bind a completed run to the loop")
    p.add_argument("--run", required=True)
    p.add_argument("--note", default=None)
    p.add_argument("--cost", default=None,
                   help="JSON object of reported cost, e.g. '{\"gpu-hours\": 1.5}' "
                        "(known units: gpu-hours, cpu-hours; runs is implicit)")

    p = sub.add_parser("decide", help="record DECIDE outcome")
    p.add_argument("--outcome", required=True, choices=sorted(DECISIONS))
    p.add_argument("--note", required=True)

    p = sub.add_parser("block", help="stop the loop")
    p.add_argument("--note", required=True)

    sub.add_parser("resume", help="clear blocked")

    p = sub.add_parser("reset", help="reset loop to FRAME")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("finish", help="close the experiment")
    p.add_argument("--outcome", default=None, choices=["advance", "stop"])

    args = ap.parse_args()
    if getattr(args, "cost", None):
        try:
            args.cost = json.loads(args.cost)
        except json.JSONDecodeError:
            print("error: --cost must be JSON", file=sys.stderr)
            return 2

    val, err = exp_dir(args)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    root, expd, name = val

    handlers = {
        "next": cmd_next, "status": cmd_status, "gate": cmd_gate,
        "record": cmd_record, "decide": cmd_decide, "block": cmd_block,
        "resume": cmd_resume, "reset": cmd_reset, "finish": cmd_finish,
    }
    return handlers[args.action](args, (root, expd, name))


if __name__ == "__main__":
    sys.exit(main())
