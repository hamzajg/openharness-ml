# /serve — Launch the experiment dashboard

Start the read-only web dashboard: a stdlib Python backend
(`skills/serve.py`) that scans the workspace for experiments and serves
the built React app in `web/dist`.

## Arguments

None required. Optional flags are passed through to `serve.py`:

- `--root <path>` — workspace root containing `experiments/` and/or
  `sources/<repo>/experiments/` (default: current directory)
- `--port <n>` — listen port (default: 7341)
- `--host <addr>` — bind address (default: 127.0.0.1)

## Workflow

1. Ensure the dashboard is built (first time or after web changes):
   ```
   cd web && npm install && npm run build
   ```
   Vite dev mode (`npm run dev`) also works and proxies `/api` to
   `127.0.0.1:7341`.
2. Launch:
   ```
   python3 skills/serve.py --root . --port 7341
   ```
   The server prints discovered experiments and the dashboard URL.
3. Open `http://127.0.0.1:7341/` — experiments list, per-experiment
   oracle state, gates, runs, metrics charts, and EXP/EVALUATION/AUDIT
   documents. Auto-refreshes every 5s.

## API

- `GET /api/experiments` — summaries across all discovered experiments
- `GET /api/experiments/<repo>/<name>` — full detail (gates, runs,
  events, markdown docs). `<repo>` is the `sources/<repo>` name or `_`
  for root-level `experiments/`.
- `GET /api/experiments/<repo>/<name>/runs/<run-id>` — run bundle
  (metrics, provenance, config, log tail)

## Rules

- Read-only observer: serve.py never writes LOOP.*, runs, or the
  registry. Same contract as upstream `oh serve`.
- Loop state is scanned with a 2s cache; experiment docs are read live.
- Stdlib only — no fastapi/flask dependency.
