#!/usr/bin/env python3
"""serve — read-only dashboard backend + static host for openharness-ml.

Scans a workspace root for experiments (`experiments/<exp>/` at the root
and under `sources/<repo>/experiments/`), reads the oracle state
(LOOP.state.json — never writes it), run bundles (metrics.json,
provenance.json, manifest.json), and EVALUATION/AUDIT markdown, and serves
them as JSON. Also hosts the built dashboard in web/dist (SPA fallback).

Observer only: this process never mutates experiment state, runs, or the
registry — same contract as upstream `oh serve` (D005 analogue).

Usage:
  serve.py [--root .] [--port 7341] [--host 127.0.0.1]
           [--web-dist web/dist]

Endpoints:
  GET /api/experiments                      experiment summaries
  GET /api/experiments/{repo}/{exp}         full detail + markdown docs
  GET /api/experiments/{repo}/{exp}/runs/{run}   run bundle detail
  GET /*                                    static dashboard (SPA fallback)

Exit 0 on clean shutdown (Ctrl-C). Exit 2 on bad args/missing dirs.
"""

import argparse
import json
import mimetypes
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

STATE_FILE = "LOOP.state.json"


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def read_text(path, limit=200_000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return None


def clean_metrics(metrics):
    if not isinstance(metrics, dict):
        return {}
    return {k: v for k, v in metrics.items()
            if not k.startswith("_")
            and isinstance(v, (int, float, str)) and not isinstance(v, bool)}


def scan_workspace(root):
    """Return list of experiment descriptors.

    Each: {repo, name, path}. repo is the sources/<repo> dir name, or
    "(root)" for experiments/ directly under root.
    """
    found = []
    candidates = []
    root_exp = os.path.join(root, "experiments")
    if os.path.isdir(root_exp):
        candidates.append(("(root)", root_exp))
    sources = os.path.join(root, "sources")
    if os.path.isdir(sources):
        for repo in sorted(os.listdir(sources)):
            exp_dir = os.path.join(sources, repo, "experiments")
            if os.path.isdir(exp_dir):
                candidates.append((repo, exp_dir))
    for repo, exp_dir in candidates:
        for name in sorted(os.listdir(exp_dir)):
            ed = os.path.join(exp_dir, name)
            if os.path.isdir(ed) and os.path.isfile(
                    os.path.join(ed, "EXP.md")):
                found.append({"repo": repo, "name": name, "path": ed})
    return found


def summarize(exp):
    ed = exp["path"]
    state = read_json(os.path.join(ed, STATE_FILE)) or {}
    runs_dir = os.path.join(ed, "runs")
    runs = []
    if os.path.isdir(runs_dir):
        for rid in sorted(os.listdir(runs_dir)):
            rd = os.path.join(runs_dir, rid)
            if not os.path.isdir(rd):
                continue
            manifest = read_json(os.path.join(rd, "manifest.json")) or {}
            metrics = clean_metrics(read_json(os.path.join(rd, "metrics.json")))
            runs.append({
                "run_id": rid,
                "status": manifest.get("status", "UNKNOWN"),
                "metrics": metrics,
                "has_config": os.path.isfile(os.path.join(rd, "config.yaml")),
            })
    gates = state.get("gates", {})
    audit = read_text(os.path.join(ed, "AUDIT.md")) or ""
    verdict = None
    for line in audit.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("AUDIT:"):
            continue
        # a filled verdict is exactly `AUDIT: <verdict>`; the template line
        # `AUDIT: PASS | CONCERNS | BLOCK` is not a verdict (audit-verdicts.md)
        rest = stripped.split(":", 1)[1].strip()
        if rest.upper() in ("PASS", "CONCERNS", "BLOCK"):
            verdict = rest.upper()
            break
    budget = state.get("budget") or {}
    used = state.get("compute_used") or {}
    events = state.get("events") or []
    return {
        "repo": exp["repo"],
        "name": exp["name"],
        "state": state.get("state", "FRAME"),
        "status": state.get("status", "running"),
        "outcome": state.get("outcome"),
        "iteration": state.get("iteration", 0),
        "budget": budget,
        "compute_used": used,
        "runs_total": len(runs),
        "runs_complete": sum(1 for r in runs if r["status"] == "COMPLETE"),
        "gates_total": len(gates),
        "gates_pending": sum(1 for g in gates.values()
                             if g.get("status") == "pending"),
        "audit_verdict": verdict,
        "last_event": events[-1] if events else "",
        "updated": state.get("updated", ""),
        "has_evaluation": os.path.isfile(os.path.join(ed, "EVALUATION.md")),
        "has_model_card": os.path.isfile(os.path.join(ed, "MODEL-CARD.md")),
    }


def experiment_detail(exp):
    d = summarize(exp)
    ed = exp["path"]
    d["exp_md"] = read_text(os.path.join(ed, "EXP.md"))
    d["evaluation_md"] = read_text(os.path.join(ed, "EVALUATION.md"))
    d["audit_md"] = read_text(os.path.join(ed, "AUDIT.md"))
    state = read_json(os.path.join(ed, STATE_FILE)) or {}
    d["gates"] = state.get("gates", {})
    d["decision"] = state.get("decision")
    d["events"] = state.get("events", [])[-50:]
    d["runs"] = []
    runs_dir = os.path.join(ed, "runs")
    if os.path.isdir(runs_dir):
        for rid in sorted(os.listdir(runs_dir)):
            rd = os.path.join(runs_dir, rid)
            if os.path.isdir(rd):
                manifest = read_json(os.path.join(rd, "manifest.json")) or {}
                prov = read_json(os.path.join(rd, "provenance.json")) or {}
                metrics = clean_metrics(read_json(os.path.join(rd, "metrics.json")))
                d["runs"].append({
                    "run_id": rid,
                    "status": manifest.get("status", "UNKNOWN"),
                    "metrics": metrics,
                    "wall_seconds": (read_json(os.path.join(rd, "metrics.json")) or {}).get("_wall_seconds"),
                    "config": read_text(os.path.join(rd, "config.yaml"), 20_000),
                    "git_sha": (prov.get("code") or {}).get("git_sha"),
                    "git_dirty": (prov.get("code") or {}).get("git_dirty"),
                    "seeds": (prov.get("determinism") or {}).get("seeds"),
                    "gpu": (prov.get("environment") or {}).get("gpu"),
                    "dataset_refs": (prov.get("data") or {}).get("dataset_refs"),
                })
    return d


def run_detail(exp, run_id):
    rd = os.path.join(exp["path"], "runs", run_id)
    if not os.path.isdir(rd):
        return None
    manifest = read_json(os.path.join(rd, "manifest.json")) or {}
    return {
        "run_id": run_id,
        "status": manifest.get("status", "UNKNOWN"),
        "manifest": manifest,
        "metrics": read_json(os.path.join(rd, "metrics.json")),
        "provenance": read_json(os.path.join(rd, "provenance.json")),
        "config": read_text(os.path.join(rd, "config.yaml"), 50_000),
        "log_tail": read_text(os.path.join(rd, "logs", "stdout.log"), 50_000)
                   or read_text(os.path.join(rd, "logs", "run.log"), 50_000),
    }


class Handler(BaseHTTPRequestHandler):
    root = "."
    web_dist = None
    experiments_cache = {"ts": 0.0, "data": []}
    CACHE_TTL = 2.0

    def _json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _experiments(self):
        import time
        now = time.time()
        if now - self.experiments_cache["ts"] > self.CACHE_TTL:
            self.experiments_cache["data"] = scan_workspace(self.root)
            self.experiments_cache["ts"] = now
        return self.experiments_cache["data"]

    def _find_exp(self, repo, name):
        for e in self._experiments():
            if e["repo"] == repo and e["name"] == name:
                return e
        return None

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        parts = [p for p in path.split("/") if p]

        if parts[:2] == ["api", "experiments"]:
            if len(parts) == 2:
                return self._json([summarize(e) for e in self._experiments()])
            if len(parts) >= 4:
                repo = parts[2] if parts[2] != "_" else "(root)"
                exp = self._find_exp(repo, parts[3])
                if not exp:
                    return self._json({"error": "experiment not found"}, 404)
                if len(parts) == 4:
                    return self._json(experiment_detail(exp))
                if len(parts) == 6 and parts[4] == "runs":
                    detail = run_detail(exp, parts[5])
                    if detail is None:
                        return self._json({"error": "run not found"}, 404)
                    return self._json(detail)
            return self._json({"error": "not found"}, 404)

        if parts[:1] == ["api"]:
            return self._json({"error": "not found"}, 404)

        self._static(path)

    def _static(self, path):
        dist = self.web_dist
        if not dist:
            return self._json({"error": "web/dist not built"}, 503)
        rel = path.lstrip("/") or "index.html"
        fpath = os.path.normpath(os.path.join(dist, rel))
        if not fpath.startswith(os.path.abspath(dist)) or \
                not os.path.isfile(fpath):
            fpath = os.path.join(dist, "index.html")  # SPA fallback
        if not os.path.isfile(fpath):
            return self._json({"error": "not found"}, 404)
        ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
        try:
            with open(fpath, "rb") as f:
                body = f.read()
        except OSError:
            return self._json({"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stderr.write("serve: " + fmt % args + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=".",
                    help="workspace root containing experiments/ and/or sources/ "
                         "(default: cwd)")
    ap.add_argument("--port", type=int, default=7341)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--web-dist", default=None,
                    help="built dashboard dir (default: <script>/../web/dist)")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"error: root not found: {root}", file=sys.stderr)
        return 2

    web_dist = args.web_dist or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "web", "dist")
    web_dist = os.path.abspath(web_dist)
    if not os.path.isdir(web_dist):
        print(f"warning: web dist not found at {web_dist} — API only; "
              f"run `cd web && npm run build`", file=sys.stderr)
        web_dist = None

    Handler.root = root
    Handler.web_dist = web_dist
    exps = scan_workspace(root)
    print(f"serve: root={root} experiments={len(exps)} "
          f"web={'on' if web_dist else 'off'}")
    for e in exps:
        print(f"  - {e['repo']}/{e['name']}")
    if not exps:
        print("  (none — create experiments via /experiment in a target repo)")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"dashboard: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
