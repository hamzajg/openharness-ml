#!/usr/bin/env python3
"""env_capture — environment probe and run provenance capture.

Two modes:

  --probe   Print a JSON summary of the environment for `/init` (ENV.md).
            Always exits 0 when it can run at all; missing GPU/frameworks
            are recorded as null, never fatal.

  --run     Write a provenance.json for a run directory. Captures git
            SHA/dirty state, python + package versions, CUDA/driver/GPU
            info, a canonical environment digest, dataset content hashes,
            seeds, and the resolved config. Exits nonzero if a required
            section cannot be produced.

Deterministic: same inputs -> same fields (timestamps excepted). No network.
"""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone


def _sh(args, cwd=None, timeout=15):
    try:
        out = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def git_info(cwd):
    sha = _sh(["git", "rev-parse", "HEAD"], cwd=cwd)
    dirty = bool(_sh(["git", "status", "--porcelain"], cwd=cwd))
    diff_hash = ""
    if dirty:
        diff = _sh(["git", "diff", "HEAD"], cwd=cwd)
        diff_hash = hashlib.sha256(diff.encode()).hexdigest()[:16] if diff else "untracked-only"
    return {"git_sha": sha or None, "git_dirty": dirty, "git_diff_hash": diff_hash or None}


def package_versions():
    """Exact versions of training-relevant packages, via importlib.metadata."""
    wanted = [
        "torch", "torchvision", "torchaudio", "tensorflow", "jax", "jaxlib",
        "transformers", "datasets", "peft", "trl", "optuna", "lightning",
        "pytorch-lightning", "keras", "scikit-learn", "numpy", "scipy",
        "pandas", "xgboost", "lightgbm", "accelerate", "deepspeed",
        "vllm", "sentence-transformers",
    ]
    try:
        from importlib.metadata import version, PackageNotFoundError
    except ImportError:  # pragma: no cover
        return {}
    found = {}
    for pkg in wanted:
        try:
            found[pkg] = version(pkg)
        except PackageNotFoundError:
            continue
    return found


def pip_freeze_hash():
    """Hash of `pip freeze` output — a resolvable lock reference."""
    freeze = _sh([sys.executable, "-m", "pip", "freeze"], timeout=30)
    if not freeze:
        return None
    return hashlib.sha256(freeze.encode()).hexdigest()


def gpu_info():
    info = {"cuda_available": None, "gpus": [], "driver_version": None,
            "cuda_version": None}
    # nvidia-smi is the most reliable cross-framework source.
    smi = _sh(["nvidia-smi", "--query-gpu=name,driver_version,memory.total",
               "--format=csv,noheader"])
    if smi:
        for line in smi.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                info["gpus"].append({"name": parts[0],
                                     "driver_version": parts[1],
                                     "memory_total": parts[2] if len(parts) > 2 else None})
        drv = _sh(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"])
        info["driver_version"] = drv.splitlines()[0].strip() if drv else None
    # torch gives CUDA runtime version when installed.
    try:
        import torch  # optional dep — guarded
        info["cuda_available"] = bool(torch.cuda.is_available())
        if info["cuda_available"]:
            info["cuda_version"] = torch.version.cuda
            info.setdefault("gpus", [])
            if not info["gpus"]:
                info["gpus"] = [{"name": torch.cuda.get_device_name(0)}]
    except Exception:
        pass
    if info["cuda_available"] is None:
        info["cuda_available"] = bool(info["gpus"])
    return info


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_hash(path):
    """Deterministic hash over a directory tree (sorted relpaths + content)."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            fp = os.path.join(root, name)
            rel = os.path.relpath(fp, path)
            h.update(rel.encode())
            try:
                h.update(file_hash(fp).encode())
            except OSError:
                h.update(b"<unreadable>")
    return h.hexdigest()


def probe():
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "packages": package_versions(),
        "pip_freeze_sha256": pip_freeze_hash(),
        "gpu": gpu_info(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def environment_hash(env):
    """Stable digest of the environment subset, for comparing two runs.

    sha256 over a canonical rendering of the python version, the sorted
    {package: version} map, and the CUDA/driver/GPU names. A sparse
    environment still yields a stable hash. Recorded always; never fatal;
    deliberately *not* part of `provenance_complete`, so capture
    completeness is unchanged (reproducibility-contract.md).
    """
    gpu = env.get("gpu") or {}
    canonical = {
        "python_version": env.get("python_version"),
        "packages": dict(sorted((env.get("packages") or {}).items())),
        "cuda_version": gpu.get("cuda_version"),
        "driver_version": gpu.get("driver_version"),
        "gpu_names": sorted(g["name"] for g in (gpu.get("gpus") or [])
                            if isinstance(g, dict) and g.get("name")),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def build_provenance(args):
    prov = {}
    prov["captured_at"] = datetime.now(timezone.utc).isoformat()
    prov["code"] = git_info(args.repo_root)
    prov["code"]["entrypoint"] = args.entrypoint
    prov["environment"] = {
        "python_version": platform.python_version(),
        "packages": package_versions(),
        "pip_freeze_sha256": pip_freeze_hash(),
        "gpu": gpu_info(),
    }
    prov["environment"]["environment_hash"] = environment_hash(prov["environment"])
    prov["determinism"] = {
        "seeds": json.loads(args.seeds) if args.seeds else {},
        "deterministic_flags": json.loads(args.flags) if args.flags else {},
        "nondeterminism_note": args.nondeterminism_note,
    }
    datasets = []
    for spec in args.dataset or []:
        # spec: name=path  or  name=path#split1,split2  (path may be file or dir)
        name, _, rest = spec.partition("=")
        path, _, splits = rest.partition("#")
        entry = {"name": name or os.path.basename(path), "path": path}
        if splits:
            entry["split"] = [s.strip() for s in splits.split(",") if s.strip()]
        if os.path.isfile(path):
            entry["sha256"] = file_hash(path)
            entry["size_bytes"] = os.path.getsize(path)
        elif os.path.isdir(path):
            entry["sha256"] = dir_hash(path)
            # Frozen datasets carry CONTRACT.json with the authoritative
            # content hash (computed over data files at freeze time).
            contract_path = os.path.join(path, "CONTRACT.json")
            if os.path.isfile(contract_path):
                try:
                    with open(contract_path) as cf:
                        c = json.load(cf)
                    if c.get("content_sha256"):
                        entry["sha256"] = c["content_sha256"]
                        entry["contract"] = contract_path
                except (OSError, json.JSONDecodeError):
                    pass
            # Split manifest: record which partition was consumed and its
            # hash, so a run's data identity includes the split (data-contract).
            manifest = os.path.join(path, "split.json")
            if os.path.isfile(manifest):
                try:
                    with open(manifest) as mf:
                        m = json.load(mf)
                    if m.get("split_sha256"):
                        entry["split_sha256"] = m["split_sha256"]
                        # default consumed split: the canonical training input
                        entry.setdefault("split", ["train"])
                except (OSError, json.JSONDecodeError):
                    pass
        else:
            entry["sha256"] = None
            entry["error"] = "path not found"
        datasets.append(entry)
    prov["data"] = {"dataset_refs": datasets,
                    "preprocessing_hash": args.preprocessing_hash,
                    "none": bool(getattr(args, "no_data", False))}
    prov["config"] = {"path": args.config,
                      "sha256": file_hash(args.config) if args.config and os.path.isfile(args.config) else None}
    return prov


def data_complete(prov):
    """Data clause of the reproducibility contract (data-contract.md §6).

    A run either declares it consumes no data (`none`) — `EXP.md` says
    `## Data — none` — or every dataset ref must carry the content hash AND
    the split hash it consumed, with a preprocessing hash alongside. Unhashed
    or unpartitioned data fails, so this section can no longer pass by default.
    """
    data = prov.get("data") or {}
    if data.get("none"):
        return True
    refs = data.get("dataset_refs")
    if not refs or not data.get("preprocessing_hash"):
        return False
    for r in refs:
        if not isinstance(r, dict) or r.get("error"):
            return False
        if not r.get("sha256") or not r.get("split") or not r.get("split_sha256"):
            return False
    return True


def provenance_complete(prov):
    """All five contract sections populated (reproducibility-contract.md)."""
    checks = [
        prov.get("code", {}).get("git_sha"),
        prov.get("code", {}).get("entrypoint"),
        bool(prov.get("determinism", {}).get("seeds")),
        prov.get("environment", {}).get("python_version"),
        data_complete(prov),
        prov.get("config", {}).get("sha256"),
    ]
    return all(checks)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true",
                      help="print environment probe JSON for /init")
    mode.add_argument("--run", action="store_true",
                      help="capture provenance.json for a run")
    ap.add_argument("--out", help="output path for provenance.json (with --run)")
    ap.add_argument("--repo-root", default=".",
                    help="repo root for git info (default: cwd)")
    ap.add_argument("--entrypoint", default="",
                    help="exact command executed (with --run)")
    ap.add_argument("--config", help="path to resolved config.yaml (with --run)")
    ap.add_argument("--seeds", default="{}",
                    help='JSON object of seeds, e.g. \'{"python":1,"numpy":1}\'')
    ap.add_argument("--flags", default="{}",
                    help='JSON object of deterministic flags')
    ap.add_argument("--nondeterminism-note", default=None,
                    help="explain unavoidable nondeterminism, if any")
    ap.add_argument("--dataset", action="append",
                    help="dataset ref as name=path[#split1,split2] (repeatable)")
    ap.add_argument("--no-data", action="store_true",
                    help="run consumes no dataset (EXP.md: '## Data — none')")
    ap.add_argument("--preprocessing-hash", default=None,
                    help="hash of preprocessing code path")
    args = ap.parse_args()

    if args.probe:
        print(json.dumps(probe(), indent=2))
        return 0

    if not args.out:
        ap.error("--run requires --out")
    prov = build_provenance(args)
    prov["provenance_complete"] = provenance_complete(prov)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(prov, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"wrote {args.out} (complete={prov['provenance_complete']})")
    return 0 if prov["provenance_complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
