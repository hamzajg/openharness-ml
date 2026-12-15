#!/usr/bin/env python3
"""run_experiment — execute one training/eval run and capture its evidence.

Creates experiments/<exp>/runs/<run-id>/ containing:

  config.yaml      resolved config, frozen at run start
  metrics.json     parsed from entrypoint output (METRIC key=value) or a
                   JSON callback file
  provenance.json  via env_capture (git SHA, seeds, packages, CUDA, data
                   hashes)
  manifest.json    status (COMPLETE|UNVERIFIED) + artifact hash references
  logs/train.log   redacted stdout+stderr of the entrypoint

The harness orchestrates and records; it never owns the training code.
Exit 0 when the run was captured (status may be UNVERIFIED), nonzero on
operational failure.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_capture  # noqa: E402

REDACTIONS = [
    (re.compile(r"(?i)(authorization|proxy-authorization)\s*[:=]\s*\S+"), r"\1: <redacted>"),
    (re.compile(r"(?i)(cookie|set-cookie)\s*[:=]\s*\S+"), r"\1: <redacted>"),
    (re.compile(r"(?i)(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)"
                r"(\s*[:=]\s*)\S+"), r"\1\2<redacted>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.DOTALL), "<redacted-private-key>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
     "<redacted-jwt>"),
]


def redact(text):
    count = 0
    for pattern, repl in REDACTIONS:
        text, n = pattern.subn(repl, text)
        count += n
    return text, count


def sha256_file(path):
    return env_capture.file_hash(path)


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_metrics(text):
    """METRIC key=value lines on stdout -> dict."""
    metrics = {}
    for line in text.splitlines():
        m = re.match(r"^\s*METRIC\s+([A-Za-z0-9_.\-/]+)\s*=\s*(\S+)\s*$", line)
        if m:
            key, val = m.group(1), m.group(2)
            try:
                metrics[key] = json.loads(val)
            except json.JSONDecodeError:
                try:
                    metrics[key] = float(val)
                except ValueError:
                    metrics[key] = val
    return metrics


ARTIFACT_KINDS = ("checkpoint", "dataset", "predictions", "log")
_KIND_HINTS = (
    ("checkpoint", ("checkpoint", "ckpt", "weights", "model",
                    ".pt", ".pth", ".safetensors", ".bin", ".onnx")),
    ("dataset", ("dataset", "datasets", ".csv", ".jsonl", ".parquet")),
    ("predictions", ("prediction", "predictions", "preds")),
)


def classify_artifact(path):
    """Best-effort artifact kind from its path (artifact-contract.md)."""
    p = path.lower()
    for kind, hints in _KIND_HINTS:
        if any(h in p for h in hints):
            return kind
    return "log"


_NO_DATA_RE = re.compile(r"(?mi)^##\s+Data\s*[—–-]+\s*none\b")


def exp_declares_no_data(exp_dir):
    """True when EXP.md declares `## Data — none` (data-contract.md §6)."""
    try:
        with open(os.path.join(exp_dir, "EXP.md")) as f:
            return _NO_DATA_RE.search(f.read()) is not None
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", required=True, help="experiment name (experiments/<exp>)")
    ap.add_argument("--run-id", default=None,
                    help="run id (default: <UTC-timestamp>-<short-hash>)")
    ap.add_argument("--config", default=None,
                    help="path to config.yaml to freeze into the run")
    ap.add_argument("--entrypoint", nargs=argparse.REMAINDER,
                    help="command to execute, after --")
    ap.add_argument("--metrics-json", default=None,
                    help="optional path the entrypoint writes metrics JSON to")
    ap.add_argument("--repo-root", default=".", help="repo root (default: cwd)")
    ap.add_argument("--dataset", action="append",
                    help="dataset ref name=path[#split1,split2]")
    ap.add_argument("--no-data", action="store_true",
                    help="run consumes no dataset (EXP.md: '## Data — none')")
    ap.add_argument("--seeds", default="{}", help="JSON object of seeds")
    ap.add_argument("--flags", default="{}", help="JSON object of deterministic flags")
    ap.add_argument("--nondeterminism-note", default=None)
    ap.add_argument("--preprocessing-hash", default=None)
    ap.add_argument("--artifact", action="append",
                    help="artifact to register in manifest.json (repeatable); "
                         "path, or kind=path to set kind explicitly "
                         "(kind in checkpoint|dataset|predictions|log)")
    args = ap.parse_args()

    if args.entrypoint and args.entrypoint[0] == "--":
        args.entrypoint = args.entrypoint[1:]
    if not args.entrypoint:
        ap.error("an entrypoint command is required (after --)")

    repo_root = os.path.abspath(args.repo_root)
    exp_dir = os.path.join(repo_root, "experiments", args.exp)
    if not os.path.isdir(exp_dir):
        print(f"error: experiment dir not found: {exp_dir}", file=sys.stderr)
        return 2
    if not os.path.isfile(os.path.join(exp_dir, "EXP.md")):
        print(f"error: {exp_dir}/EXP.md missing — run FRAME first", file=sys.stderr)
        return 2

    run_id = args.run_id or f"{utc_now()}-{hashlib.sha256(repr(args.entrypoint).encode()).hexdigest()[:6]}"
    run_dir = os.path.join(exp_dir, "runs", run_id)
    if os.path.exists(run_dir):
        # Adopt a CONFIGURE-stage dir (has config.yaml, no manifest yet);
        # refuse to re-run a completed run.
        if os.path.isfile(os.path.join(run_dir, "manifest.json")):
            print(f"error: run already completed: {run_dir}", file=sys.stderr)
            return 2
        if not os.path.isfile(os.path.join(run_dir, "config.yaml")):
            print(f"error: run dir exists without config.yaml: {run_dir}", file=sys.stderr)
            return 2
    else:
        os.makedirs(os.path.join(run_dir, "logs"), exist_ok=True)
        os.makedirs(os.path.join(run_dir, "plots"), exist_ok=True)
    os.makedirs(os.path.join(run_dir, "logs"), exist_ok=True)
    os.makedirs(os.path.join(run_dir, "plots"), exist_ok=True)

    # 1. Freeze config.
    config_src = args.config or os.path.join(run_dir, "config.yaml")
    if args.config:
        import shutil
        dst = os.path.join(run_dir, "config.yaml")
        if os.path.abspath(args.config) != os.path.abspath(dst):
            shutil.copyfile(args.config, dst)
    frozen_config = os.path.join(run_dir, "config.yaml")
    if not os.path.isfile(frozen_config):
        with open(frozen_config, "w") as f:
            f.write("# no config supplied — entrypoint used defaults\n")

    # 2. Provenance (before execution, per reproducibility contract).
    entrypoint_str = " ".join(args.entrypoint)
    prov = env_capture.build_provenance(argparse.Namespace(
        repo_root=repo_root, entrypoint=entrypoint_str,
        config=frozen_config, seeds=args.seeds, flags=args.flags,
        nondeterminism_note=args.nondeterminism_note,
        dataset=args.dataset or [],
        preprocessing_hash=args.preprocessing_hash,
        no_data=args.no_data or exp_declares_no_data(exp_dir),
    ))
    complete = env_capture.provenance_complete(prov)
    prov["provenance_complete"] = complete
    with open(os.path.join(run_dir, "provenance.json"), "w") as f:
        json.dump(prov, f, indent=2, sort_keys=True)
        f.write("\n")

    # 3. Execute entrypoint.
    import time
    log_path = os.path.join(run_dir, "logs", "train.log")
    t0 = time.monotonic()
    proc = subprocess.run(
        args.entrypoint, cwd=repo_root,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    wall = round(time.monotonic() - t0, 3)
    raw_log = proc.stdout or ""
    redacted_log, n_red = redact(raw_log)
    with open(log_path, "w") as f:
        f.write(redacted_log)
        if not redacted_log.endswith("\n"):
            f.write("\n")

    # 4. Metrics: stdout METRIC lines + optional JSON callback.
    metrics = parse_metrics(raw_log)
    metrics["_exit_code"] = proc.returncode
    metrics["_wall_seconds"] = wall
    if args.metrics_json and os.path.isfile(args.metrics_json):
        try:
            with open(args.metrics_json) as f:
                cb = json.load(f)
            if isinstance(cb, dict):
                cb.pop("_exit_code", None)
                metrics.update(cb)
        except json.JSONDecodeError as e:
            print(f"warning: metrics-json unreadable: {e}", file=sys.stderr)

    with open(os.path.join(run_dir, "metrics.json"), "w") as f:
        json.dump(metrics, f, indent=2, sort_keys=True)
        f.write("\n")

    # 5. Manifest: status + artifact references.
    artifacts = []
    for spec in args.artifact or []:
        kind_override, sep, rest = spec.partition("=")
        if not (sep and kind_override in ARTIFACT_KINDS):
            kind_override, rest = None, spec
        apath_abs = rest if os.path.isabs(rest) else os.path.join(repo_root, rest)
        if not os.path.exists(apath_abs):
            print(f"warning: artifact not found: {rest}", file=sys.stderr)
            continue
        kind = kind_override or classify_artifact(rest)
        artifacts.append({
            "path": os.path.relpath(apath_abs, repo_root),
            "sha256": sha256_file(apath_abs) if os.path.isfile(apath_abs) else env_capture.dir_hash(apath_abs),
            "size_bytes": (os.path.getsize(apath_abs) if os.path.isfile(apath_abs)
                           else sum(os.path.getsize(os.path.join(r, fn))
                                    for r, _, fns in os.walk(apath_abs) for fn in fns)),
            "kind": kind,
            "created": datetime.now(timezone.utc).isoformat(),
            "resumable": kind in ("checkpoint", "dataset"),
        })
    status = "COMPLETE" if (complete and metrics and proc.returncode == 0) else "UNVERIFIED"
    manifest = {
        "run_id": run_id,
        "experiment": args.exp,
        "status": status,
        "provenance_complete": complete,
        "exit_code": proc.returncode,
        "redactions": n_red,
        "artifacts": artifacts,
        "created": datetime.now(timezone.utc).isoformat(),
    }
    with open(os.path.join(run_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")

    print(f"run {run_id}: status={status} exit={proc.returncode} "
          f"metrics={len([k for k in metrics if not k.startswith('_')])} "
          f"dir={run_dir}")
    if status == "UNVERIFIED":
        print("warning: run is UNVERIFIED — incomplete provenance or no "
              "metrics or nonzero exit; it cannot support claims",
              file=sys.stderr)
    return 0 if proc.returncode == 0 else proc.returncode


if __name__ == "__main__":
    sys.exit(main())
