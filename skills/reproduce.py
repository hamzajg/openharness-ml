#!/usr/bin/env python3
"""reproduce — verify a reproduction run against the run a claim rests on.

Compares a reproduction run against another run's recorded provenance and
metrics, and writes
`experiments/<exp>/runs/<repro-id>/reproduction.json` (schema
`openharness.reproduction/1`, see `SELF/blocks/reproducibility-contract.md`).

Two runs are compared by their *reproduction identity* — the tuple derived
from `provenance.json` (code SHA + dirty diff, seeds, deterministic flags,
environment digest, preprocessing hash, config hash, and each dataset's
content + split hash). A mismatch is INCOMPARABLE and is reported key by
key, never silently compared. Otherwise the shared numeric metrics are
compared: a metric deviates when `|repro − original| > tolerance`. The
tolerance resolves from `--tolerance`, else `Reproduction tolerance` in
`EXP.md ## Reproducibility`, else the `nondeterminism_tolerance` under
Success criteria, else 0 (exact). Any deviation → deviated; all within →
reproduced.

Usage:
  reproduce.py --exp <name> --run <repro-id> --of <original-id>
               [--repo-root .] [--tolerance <δ>]

Exit codes: 0 reproduced · 1 deviated · 3 incomparable · 2 usage/data
error. Stdlib only, deterministic, no network.
"""

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare  # noqa: E402

SCHEMA = "openharness.reproduction/1"
VERDICTS = ("reproduced", "deviated", "incomparable")
_EXIT = {"reproduced": 0, "deviated": 1, "incomparable": 3}


def write_json(path, doc):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def provenance_present(run_dir):
    return os.path.isfile(os.path.join(run_dir, "provenance.json"))


def identity(run_dir):
    """The reproduction identity tuple derived from a run's provenance.

    One source of truth — the tuple is derived on demand, never duplicated
    on disk (reproducibility-contract.md §Reproduction identity).
    """
    prov = compare.read_json(os.path.join(run_dir, "provenance.json"))
    code = prov.get("code") or {}
    det = prov.get("determinism") or {}
    env = prov.get("environment") or {}
    data = prov.get("data") or {}
    cfg = prov.get("config") or {}
    refs = []
    for r in data.get("dataset_refs") or []:
        if not isinstance(r, dict):
            continue
        refs.append({"name": r.get("name"),
                     "content_sha256": r.get("sha256"),
                     "split_sha256": r.get("split_sha256")})
    refs.sort(key=lambda x: (x.get("name") or "", x.get("content_sha256") or ""))
    return {
        "code_sha": code.get("git_sha"),
        "code_diff_hash": code.get("git_diff_hash"),
        "seeds": det.get("seeds") or {},
        "deterministic_flags": det.get("deterministic_flags") or {},
        "environment_hash": env.get("environment_hash"),
        "preprocessing_hash": data.get("preprocessing_hash"),
        "config_sha256": cfg.get("sha256"),
        "data": refs,
    }


def identity_diff(a, b):
    """Identity keys whose values differ between two identities."""
    return sorted(k for k in a if a.get(k) != b.get(k))


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _section(text, heading):
    m = re.search(rf"^##\s+{heading}\b(.*?)(?=^##\s|\Z)", text,
                  re.DOTALL | re.MULTILINE)
    return m.group(1) if m else None


def _label_value(section, label):
    """The raw value of a 'Label: value' line, or None (placeholders excluded)."""
    if section is None:
        return None
    m = re.search(rf"{label}\s*:\s*(.+)", section, re.IGNORECASE)
    if not m:
        return None
    val = m.group(1).strip()
    if "<<" in val or ">>" in val or val.lower() in ("none", "n/a", ""):
        return None
    return val


def _first_number(text, default=0.0):
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)
    return float(m.group()) if m else default


def reproduction_tolerance(expd, override):
    """Per-metric |Δ| tolerance: --tolerance, else EXP.md, else 0 (exact).

    Resolution (reproducibility-contract.md): the CLI override wins, then
    `Reproduction tolerance` in `## Reproducibility`, then
    `nondeterminism_tolerance` under Success criteria, else exact.
    """
    if override is not None:
        return override
    text = _read(os.path.join(expd, "EXP.md"))
    for heading, label in (("Reproducibility", "Reproduction tolerance"),
                           ("Success criteria", "nondeterminism_tolerance")):
        val = _label_value(_section(text, heading), label)
        if val is not None:
            return _first_number(val, default=0.0)
    return 0.0


def compare_metrics(orig_dir, repro_dir, tolerance):
    """Shared numeric metrics compared within `tolerance`."""
    orig = compare.load_run_metrics(orig_dir)
    repro = compare.load_run_metrics(repro_dir)
    rows = []
    for key in sorted(set(orig) & set(repro)):
        delta = repro[key] - orig[key]
        rows.append({"metric": key, "original": orig[key],
                     "reproduction": repro[key], "delta": delta,
                     "verdict": "within" if abs(delta) <= tolerance else "deviated"})
    return rows


def build(repo_root, exp, repro_id, original_id, override_tolerance):
    """The reproduction record, or (None, exit-code) on a data error."""
    expd = os.path.join(repo_root, "experiments", exp)
    if not os.path.isdir(expd):
        print(f"error: experiment dir not found: {expd}", file=sys.stderr)
        return None, 2
    orig_dir = compare.find_run_dir(repo_root, exp, original_id)
    repro_dir = compare.find_run_dir(repo_root, exp, repro_id)
    if not orig_dir:
        print(f"error: run not found: experiments/{exp}/runs/{original_id}", file=sys.stderr)
        return None, 2
    if not repro_dir:
        print(f"error: run not found: experiments/{exp}/runs/{repro_id}", file=sys.stderr)
        return None, 2
    if not (provenance_present(orig_dir) and provenance_present(repro_dir)):
        print("error: both runs need a provenance.json to derive an identity",
              file=sys.stderr)
        return None, 2

    tolerance = reproduction_tolerance(expd, override_tolerance)
    ident_o, ident_r = identity(orig_dir), identity(repro_dir)
    diff = identity_diff(ident_o, ident_r)
    if diff:
        verdict, metrics = "incomparable", []
    else:
        metrics = compare_metrics(orig_dir, repro_dir, tolerance)
        if not metrics:
            print("error: the runs share no numeric metric to compare",
                  file=sys.stderr)
            return None, 2
        verdict = ("deviated" if any(m["verdict"] == "deviated" for m in metrics)
                   else "reproduced")

    doc = {
        "schema": SCHEMA,
        "experiment": exp,
        "original": original_id,
        "reproduction": repro_id,
        "identity_match": not diff,
        "identity_diff": diff,
        "tolerance": tolerance,
        "metrics": metrics,
        "verdict": verdict,
    }
    return doc, None


def summarize(doc):
    print(f"reproduction: {doc['experiment']}  {doc['original']} -> {doc['reproduction']}")
    if doc["identity_match"]:
        print(f"identity: match  tolerance={doc['tolerance']}")
    else:
        print(f"identity: MISMATCH ({', '.join(doc['identity_diff'])})  "
              f"tolerance={doc['tolerance']}")
    for m in doc["metrics"]:
        print(f"  {m['metric']:<28} orig={m['original']:.6g} "
              f"repro={m['reproduction']:.6g} Δ={m['delta']:+.3g}  {m['verdict']}")
    print(f"verdict: {doc['verdict']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", required=True, help="experiment name")
    ap.add_argument("--run", required=True, help="reproduction run-id")
    ap.add_argument("--of", required=True, help="original run-id the claim rests on")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--tolerance", type=float, default=None,
                    help="per-metric |Δ| tolerance (default: EXP.md, else 0 exact)")
    args = ap.parse_args()

    repo_root = os.path.abspath(args.repo_root)
    doc, code = build(repo_root, args.exp, args.run, args.of, args.tolerance)
    if code is not None:
        return code

    out = os.path.join(repo_root, "experiments", args.exp, "runs", args.run,
                       "reproduction.json")
    write_json(out, doc)
    summarize(doc)
    print(f"\nwrote {out}")
    return _EXIT[doc["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
