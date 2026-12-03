#!/usr/bin/env python3
"""track — local experiment registry (SQLite).

Tracks runs, their metrics, and their verification status so compare.py,
the oracle, and humans can query experiment history without re-parsing
every run directory.

DB location: --db or $OPENHARNESS_ML_DB or .openharness-ml/track.db under
the repo root (gitignored local state).

Commands:
  register --exp <name> --run-dir <path> [--note ...]
  list     [--exp <name>] [--metric <key>] [--json]
  get      --run-id <id> [--exp <name>]
  status   --exp <name>            # per-experiment rollup
  export   --exp <name> --out <path>   # JSON dump for compare.py/audit

Exit 0 on success, 2 on usage/data errors.
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    experiment  TEXT NOT NULL,
    run_dir     TEXT NOT NULL,
    status      TEXT NOT NULL,
    git_sha     TEXT,
    registered_at TEXT NOT NULL,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
    run_id  TEXT NOT NULL REFERENCES runs(run_id),
    key     TEXT NOT NULL,
    value   REAL,
    value_text TEXT,
    PRIMARY KEY (run_id, key)
);
CREATE INDEX IF NOT EXISTS idx_runs_exp ON runs(experiment);
"""


def default_db():
    env = os.environ.get("OPENHARNESS_ML_DB")
    if env:
        return env
    return os.path.join(os.getcwd(), ".openharness-ml", "track.db")


def connect(db_path):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    return con


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def cmd_register(args, con):
    run_dir = os.path.abspath(args.run_dir)
    manifest = _read_json(os.path.join(run_dir, "manifest.json"))
    metrics = _read_json(os.path.join(run_dir, "metrics.json"))
    prov = _read_json(os.path.join(run_dir, "provenance.json"))
    run_id = args.run_id or manifest.get("run_id") or os.path.basename(run_dir)
    exp = args.exp or manifest.get("experiment") or ""
    status = manifest.get("status", "UNVERIFIED")
    if not exp:
        print("error: experiment name required (--exp or manifest)", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc).isoformat()
    con.execute(
        "INSERT OR REPLACE INTO runs (run_id, experiment, run_dir, status,"
        " git_sha, registered_at, note) VALUES (?,?,?,?,?,?,?)",
        (run_id, exp, run_dir, status,
         (prov.get("code") or {}).get("git_sha"), now, args.note),
    )
    con.execute("DELETE FROM metrics WHERE run_id=?", (run_id,))
    for k, v in metrics.items():
        if k.startswith("_"):
            continue
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            con.execute("INSERT INTO metrics (run_id,key,value) VALUES (?,?,?)",
                        (run_id, k, float(v)))
        elif isinstance(v, str):
            try:
                con.execute("INSERT INTO metrics (run_id,key,value) VALUES (?,?,?)",
                            (run_id, k, float(v)))
            except ValueError:
                con.execute("INSERT INTO metrics (run_id,key,value_text) VALUES (?,?,?)",
                            (run_id, k, v))
        elif isinstance(v, (list, dict)):
            con.execute("INSERT INTO metrics (run_id,key,value_text) VALUES (?,?,?)",
                        (run_id, k, json.dumps(v)))
    con.commit()
    print(f"registered {run_id} ({exp}, status={status}, "
          f"{len([k for k in metrics if not k.startswith('_')])} metrics)")
    return 0


def cmd_list(args, con):
    q = ("SELECT r.run_id, r.experiment, r.status, r.registered_at,"
         " GROUP_CONCAT(m.key || '=' || COALESCE(m.value, m.value_text), '; ')"
         " FROM runs r LEFT JOIN metrics m ON m.run_id = r.run_id")
    cond, params = [], []
    if args.exp:
        cond.append("r.experiment=?")
        params.append(args.exp)
    if args.metric:
        cond.append("EXISTS (SELECT 1 FROM metrics m2 WHERE m2.run_id=r.run_id AND m2.key=?)")
        params.append(args.metric)
    if cond:
        q += " WHERE " + " AND ".join(cond)
    q += " GROUP BY r.run_id ORDER BY r.registered_at DESC"
    rows = con.execute(q, params).fetchall()
    if args.json:
        print(json.dumps([{"run_id": r[0], "experiment": r[1], "status": r[2],
                           "registered_at": r[3], "metrics": r[4]} for r in rows],
                         indent=2))
    else:
        for r in rows:
            print(f"{r[0]}  {r[1]:<24} {r[2]:<11} {r[4] or ''}")
    return 0


def cmd_get(args, con):
    q = "SELECT * FROM runs WHERE run_id=?"
    params = [args.run_id]
    if args.exp:
        q += " AND experiment=?"
        params.append(args.exp)
    row = con.execute(q, params).fetchone()
    if not row:
        print(f"error: run not found: {args.run_id}", file=sys.stderr)
        return 2
    cols = [d[0] for d in con.execute("SELECT * FROM runs LIMIT 0").description]
    rec = dict(zip(cols, row))
    rec["metrics"] = {k: v for k, v in con.execute(
        "SELECT key, COALESCE(value, value_text) FROM metrics WHERE run_id=?",
        (args.run_id,)).fetchall()}
    print(json.dumps(rec, indent=2))
    return 0


def cmd_status(args, con):
    rows = con.execute(
        "SELECT status, COUNT(*) FROM runs WHERE experiment=? GROUP BY status",
        (args.exp,)).fetchall()
    total = sum(c for _, c in rows)
    print(f"experiment {args.exp}: {total} run(s)")
    for status, count in rows:
        print(f"  {status:<11} {count}")
    best = con.execute(
        "SELECT r.run_id, m.key, m.value FROM runs r JOIN metrics m"
        " ON m.run_id=r.run_id WHERE r.experiment=? AND r.status='COMPLETE'"
        " ORDER BY m.value DESC LIMIT 5", (args.exp,)).fetchall()
    if best:
        print("top metric rows:")
        for run_id, key, val in best:
            print(f"  {run_id}  {key}={val}")
    return 0


def cmd_export(args, con):
    rows = con.execute(
        "SELECT r.run_id, r.run_dir, r.status, r.git_sha, r.registered_at,"
        " m.key, COALESCE(m.value, m.value_text)"
        " FROM runs r LEFT JOIN metrics m ON m.run_id=r.run_id"
        " WHERE r.experiment=? ORDER BY r.registered_at", (args.exp,)).fetchall()
    runs = {}
    for run_id, run_dir, status, sha, ts, key, val in rows:
        rec = runs.setdefault(run_id, {"run_id": run_id, "run_dir": run_dir,
                                       "status": status, "git_sha": sha,
                                       "registered_at": ts, "metrics": {}})
        if key is not None:
            rec["metrics"][key] = val
    with open(args.out, "w") as f:
        json.dump({"experiment": args.exp, "runs": list(runs.values())},
                  f, indent=2)
        f.write("\n")
    print(f"exported {len(runs)} run(s) to {args.out}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None, help="sqlite path (default: .openharness-ml/track.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("register", help="register a run directory")
    p.add_argument("--exp", default=None)
    p.add_argument("--run-id", default=None)
    p.add_argument("--run-dir", required=True)
    p.add_argument("--note", default=None)
    p.set_defaults(fn=cmd_register)

    p = sub.add_parser("list", help="list runs")
    p.add_argument("--exp", default=None)
    p.add_argument("--metric", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("get", help="show one run")
    p.add_argument("--run-id", required=True)
    p.add_argument("--exp", default=None)
    p.set_defaults(fn=cmd_get)

    p = sub.add_parser("status", help="per-experiment rollup")
    p.add_argument("--exp", required=True)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("export", help="export experiment runs as JSON")
    p.add_argument("--exp", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_export)

    args = ap.parse_args()
    db = args.db or default_db()
    con = connect(db)
    try:
        return args.fn(args, con)
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
