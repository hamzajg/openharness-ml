import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { api, type ExperimentDetail as Detail, type RunInfo } from '../api'
import { Card, Pill, statusTone, verdictTone } from '../components/ui'

const STATES = ['FRAME', 'GATES', 'CONFIGURE', 'TRAIN', 'EVALUATE', 'RECORD', 'DECIDE']

function StateStrip({ state, status }: { state: string; status: string }) {
  const idx = STATES.indexOf(state)
  const done = status === 'done'
  return (
    <div className="flex flex-wrap items-center gap-1">
      {STATES.map((s, i) => {
        const active = i === idx && !done
        const passed = done || i < idx
        return (
          <div key={s} className="flex items-center gap-1">
            <span
              className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                active
                  ? 'bg-[var(--color-accent)]/20 text-[var(--color-accent)] border border-[var(--color-accent)]/50'
                  : passed
                    ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/30'
                    : 'bg-[var(--color-panel2)] text-[var(--color-dim)] border border-[var(--color-line)]'
              }`}
            >
              {s}
            </span>
            {i < STATES.length - 1 && <span className="text-[var(--color-line)]">→</span>}
          </div>
        )
      })}
      {done && <Pill tone="green">done</Pill>}
    </div>
  )
}

function MetricChart({ runs }: { runs: RunInfo[] }) {
  const metrics = useMemo(() => {
    const keys = new Set<string>()
    runs.forEach((r) => Object.keys(r.metrics).forEach((k) => keys.add(k)))
    return [...keys].filter((k) => k !== 'device' && k !== 'n_test')
  }, [runs])
  const [metric, setMetric] = useState<string>(metrics[0] ?? '')
  useEffect(() => setMetric(metrics[0] ?? ''), [metrics])
  if (!runs.length) return null
  const vals = runs.map((r) => Number(r.metrics[metric]))
  const nums = vals.filter((v) => Number.isFinite(v))
  if (!nums.length) return null
  const min = Math.min(...nums)
  const max = Math.max(...nums)
  const span = max - min || 1
  return (
    <Card title="metrics across runs">
      <div className="mb-2 flex flex-wrap gap-1">
        {metrics.map((m) => (
          <button
            key={m}
            onClick={() => setMetric(m)}
            className={`rounded px-2 py-0.5 text-[11px] ${
              m === metric
                ? 'bg-[var(--color-accent)]/20 text-[var(--color-accent)]'
                : 'bg-[var(--color-panel2)] text-[var(--color-dim)] hover:text-[var(--color-text)]'
            }`}
          >
            {m}
          </button>
        ))}
      </div>
      <div className="flex h-28 items-end gap-2">
        {runs.map((r, i) => {
          const v = vals[i]
          const h = Number.isFinite(v) ? Math.max(4, ((v - min) / span) * 100) : 0
          return (
            <div key={r.run_id} className="flex flex-1 flex-col items-center gap-1">
              <span className="text-[10px] text-[var(--color-dim)]">{Number.isFinite(v) ? v.toFixed(3) : '—'}</span>
              <div
                className="w-full rounded-t bg-[var(--color-accent)]/70"
                style={{ height: `${h}%` }}
                title={`${r.run_id}: ${metric}=${v}`}
              />
              <span className="max-w-full truncate text-[10px] text-[var(--color-dim)]">{r.run_id}</span>
            </div>
          )
        })}
      </div>
      <div className="mt-1 text-[10px] text-[var(--color-dim)]">
        range {min.toFixed(4)} – {max.toFixed(4)}
      </div>
    </Card>
  )
}

function Doc({ title, text }: { title: string; text: string | null }) {
  const [open, setOpen] = useState(false)
  if (!text) return null
  return (
    <Card>
      <button onClick={() => setOpen(!open)} className="flex w-full items-center justify-between text-left">
        <span className="text-sm font-semibold">{title}</span>
        <span className="text-xs text-[var(--color-dim)]">{open ? 'collapse' : 'expand'}</span>
      </button>
      {open && (
        <div className="prose-ml mt-3 max-h-[32rem] overflow-y-auto text-sm">
          <ReactMarkdown>{text}</ReactMarkdown>
        </div>
      )}
    </Card>
  )
}

export default function ExperimentDetail() {
  const { repo = '', name = '' } = useParams()
  const [d, setD] = useState<Detail | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    const load = () =>
      api
        .experiment(decodeURIComponent(repo), decodeURIComponent(name))
        .then((x) => live && setD(x))
        .catch((e) => live && setErr(String(e)))
    load()
    const t = setInterval(load, 5000)
    return () => {
      live = false
      clearInterval(t)
    }
  }, [repo, name])

  if (err) return <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-red-300">{err}</div>
  if (!d) return <div className="text-[var(--color-dim)]">loading…</div>

  const budgetRuns = d.budget.runs
  const usedRuns = d.compute_used.runs ?? 0

  return (
    <div className="space-y-4">
      <div>
        <Link to="/" className="text-xs text-[var(--color-dim)] hover:text-[var(--color-text)]">
          ← experiments
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-bold">{d.name}</h1>
          <span className="text-sm text-[var(--color-dim)]">{d.repo}</span>
          <Pill tone={statusTone(d.status, d.outcome)}>{d.status}{d.outcome ? ` / ${d.outcome}` : ''}</Pill>
          {d.audit_verdict && <Pill tone={verdictTone(d.audit_verdict)}>AUDIT {d.audit_verdict}</Pill>}
        </div>
      </div>

      <Card title="oracle state">
        <StateStrip state={d.state} status={d.status} />
        <div className="mt-3 grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
          <div><span className="text-[var(--color-dim)]">iteration</span><div className="mono">{d.iteration}</div></div>
          <div>
            <span className="text-[var(--color-dim)]">compute</span>
            <div className="mono">
              {usedRuns}{budgetRuns != null ? ` / ${budgetRuns}` : ''} runs
            </div>
          </div>
          <div><span className="text-[var(--color-dim)]">runs</span><div className="mono">{d.runs_complete} complete / {d.runs_total} total</div></div>
          <div><span className="text-[var(--color-dim)]">gates pending</span><div className="mono">{d.gates_pending} / {d.gates_total}</div></div>
        </div>
        {budgetRuns != null && (
          <div className="mt-3 h-1.5 overflow-hidden rounded bg-[var(--color-panel2)]">
            <div
              className="h-full bg-[var(--color-accent)]"
              style={{ width: `${Math.min(100, (usedRuns / budgetRuns) * 100)}%` }}
            />
          </div>
        )}
        {d.decision && (
          <div className="mt-3 text-xs text-[var(--color-dim)]">
            last decision: <span className="mono text-[var(--color-text)]">{d.decision.outcome}</span> — {d.decision.note}
          </div>
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="gates">
          {Object.keys(d.gates).length === 0 && <div className="text-sm text-[var(--color-dim)]">no gates recorded</div>}
          <table className="w-full text-sm">
            <tbody>
              {Object.entries(d.gates).map(([gid, g]) => (
                <tr key={gid} className="border-t border-[var(--color-line)]">
                  <td className="py-1.5 pr-3 mono text-xs">{gid}</td>
                  <td className="py-1.5 pr-3">{g.title ?? ''}</td>
                  <td className="py-1.5">
                    <Pill
                      tone={
                        g.status === 'met' ? 'green' : g.status === 'waived' ? 'blue' : g.status === 'failed' ? 'red' : 'dim'
                      }
                    >
                      {g.status}
                    </Pill>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>

        <Card title="runs">
          {d.runs.length === 0 && <div className="text-sm text-[var(--color-dim)]">no runs yet</div>}
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-[var(--color-dim)]">
                  <th className="py-1 pr-3">run</th>
                  <th className="py-1 pr-3">status</th>
                  {['accuracy', 'f1_macro', 'final_loss', 'train_loss'].map((m) => (
                    <th key={m} className="py-1 pr-3">{m}</th>
                  ))}
                  <th className="py-1">wall</th>
                </tr>
              </thead>
              <tbody>
                {d.runs.map((r) => (
                  <tr key={r.run_id} className="border-t border-[var(--color-line)]">
                    <td className="py-1.5 pr-3 mono text-xs">{r.run_id}</td>
                    <td className="py-1.5 pr-3">
                      <Pill tone={r.status === 'COMPLETE' ? 'green' : r.status === 'UNVERIFIED' ? 'amber' : 'dim'}>
                        {r.status}
                      </Pill>
                    </td>
                    {['accuracy', 'f1_macro', 'final_loss', 'train_loss'].map((m) => (
                      <td key={m} className="py-1.5 pr-3 mono text-xs">
                        {r.metrics[m] != null ? Number(r.metrics[m]).toFixed(4) : '—'}
                      </td>
                    ))}
                    <td className="py-1.5 mono text-xs text-[var(--color-dim)]">
                      {r.wall_seconds != null ? `${r.wall_seconds.toFixed(1)}s` : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-2 text-[11px] text-[var(--color-dim)]">
            full bundle (provenance, config, logs) via{' '}
            <code>GET /api/experiments/{d.repo}/{d.name}/runs/&lt;run-id&gt;</code>
          </div>
        </Card>
      </div>

      <MetricChart runs={d.runs} />

      <div className="grid gap-4 lg:grid-cols-3">
        <Doc title="EXP.md" text={d.exp_md} />
        <Doc title="EVALUATION.md" text={d.evaluation_md} />
        <Doc title="AUDIT.md" text={d.audit_md} />
      </div>

      {d.events.length > 0 && (
        <Card title="oracle events">
          <div className="mono max-h-48 space-y-0.5 overflow-y-auto text-xs text-[var(--color-dim)]">
            {d.events.map((ev, i) => (
              <div key={i}>{ev}</div>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
