#!/usr/bin/env python3
"""contract_sync — verify vendored shared contracts still match upstream.

openharness-ml vendors four shared contracts from the `openharness` repo
(see CONTRACTS.md and SELF/sync.json). Upstream has no literal counterpart
files — the semantics live in skills/agents — so "in sync" means the
upstream *invariants* each contract depends on still exist.

This script checks, for every vendored contract in SELF/sync.json:
  1. the vendored file still carries the "Shared contract" do-not-diverge
     header (guards against silent local edits),
  2. every listed upstream source file exists in the upstream repo,
  3. every required semantic marker is still present in that source.

It also reports whether the upstream repo HEAD has moved past the pinned
SHA (drift signal — review recommended, not a failure).

Usage:
  contract_sync.py [--upstream <path>] [--manifest <path>] [--json]

Exit 0 = all invariants hold (sha drift is a warning only).
Exit 1 = missing header, missing upstream file, or missing marker.
Exit 2 = usage/manifest errors.
"""

import argparse
import json
import os
import subprocess
import sys


def git_head(repo):
    try:
        out = subprocess.run(
            ["git", "-C", repo, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=".",
                    help="openharness-ml root (default: cwd)")
    ap.add_argument("--upstream", default=None,
                    help="path to openharness checkout "
                         "(default: $OPENHARNESS_HOME or ../openharness)")
    ap.add_argument("--manifest", default=None,
                    help="sync manifest path (default: SELF/sync.json)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    root = os.path.abspath(args.repo_root)
    manifest_path = args.manifest or os.path.join(root, "SELF", "sync.json")
    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"error: cannot read manifest {manifest_path}: {e}", file=sys.stderr)
        return 2

    upstream = args.upstream or os.environ.get("OPENHARNESS_HOME") \
        or os.path.join(os.path.dirname(root), "openharness")
    upstream = os.path.abspath(upstream)
    if not os.path.isdir(os.path.join(upstream, ".git")) and \
            not os.path.isfile(os.path.join(upstream, ".git")):
        print(f"error: upstream repo not found: {upstream} "
              f"(pass --upstream or set OPENHARNESS_HOME)", file=sys.stderr)
        return 2

    pinned = manifest.get("upstream", {}).get("pinned_sha", "")
    head = git_head(upstream)
    sha_drift = bool(head and pinned and not head.startswith(pinned))

    results = []
    failures = []
    for contract, spec in manifest.get("contracts", {}).items():
        entry = {"contract": contract, "checks": [], "ok": True}
        vpath = os.path.join(root, contract)
        vtext = read(vpath)
        if vtext is None:
            entry["checks"].append(f"vendored file missing: {contract}")
            entry["ok"] = False
        elif "Shared contract" not in vtext:
            entry["checks"].append("do-not-diverge header missing — "
                                   "file may have been locally edited")
            entry["ok"] = False
        for src in spec.get("upstream_sources", []):
            spath = os.path.join(upstream, src)
            if not os.path.isfile(spath):
                entry["checks"].append(f"upstream source missing: {src}")
                entry["ok"] = False
                continue
            stext = read(spath) or ""
            for marker in spec.get("markers", {}).get(src, []):
                if marker not in stext:
                    entry["checks"].append(
                        f"marker drift: '{marker}' not found in upstream {src}")
                    entry["ok"] = False
        results.append(entry)
        if not entry["ok"]:
            failures.append(contract)

    report = {
        "upstream": upstream,
        "pinned_sha": pinned,
        "upstream_head": head,
        "sha_drift": sha_drift,
        "contracts": results,
        "ok": not failures,
    }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"upstream: {upstream}")
        print(f"pinned:   {pinned or '?'}  head: {head or '?'}"
              + ("  (DRIFT — upstream moved; review recommended)" if sha_drift else ""))
        for e in results:
            status = "OK " if e["ok"] else "DRIFT"
            print(f"[{status}] {e['contract']}")
            for c in e["checks"]:
                print(f"       - {c}")
        if failures:
            print(f"\n{len(failures)} contract(s) out of sync: "
                  f"{', '.join(failures)}")
        else:
            print("\nall shared contracts in sync")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
