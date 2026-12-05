import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type ExperimentSummary } from '../api'
import { Card, Pill, statusTone, verdictTone } from '../components/ui'

export default function Experiments() {
  const [exps, setExps] = useState<ExperimentSummary[] | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    const load = () =>
      api
        .experiments()
        .then((d) => live && setExps(d))
        .catch((e) => live && setErr(String(e)))
    load()
    const t = setInterval(load, 5000)
    return () => {
      live = false
      clearInterval(t)
    }
  }, [])

  if (err) return <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-red-300">{err}</div>
  if (!exps) return <div className="text-[var(--color-dim)]">loading…</div>

  const done = exps.filter((e) => e.status === 'done').length
  const running = exps.filter((e) => e.status === 'running').length

  return (
    <div className="space-y-4">
      <div className="flex items-baseline gap-4">
        <h1 className="text-xl font-bold">Experiments</h1>
        <span className="text-sm text-[var(--color-dim)]">
          {exps.length} total · {running} running · {done} done
        </span>
      </div>
      {exps.length === 0 && (
        <Card>
          <p className="text-sm text-[var(--color-dim)]">
            No experiments found. Run <code>/init</code> then <code>/experiment &lt;name&gt;</code> in a
            target repo under <code>sources/</code>.
          </p>
        </Card>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {exps.map((e) => (
          <Link
            key={`${e.repo}/${e.name}`}
            to={`/experiments/${encodeURIComponent(e.repo)}/${encodeURIComponent(e.name)}`}
            className="block"
          >
            <Card className="h-full transition-colors hover:border-[var(--color-accent)]">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-semibold">{e.name}</div>
                  <div className="text-xs text-[var(--color-dim)]">{e.repo}</div>
                </div>
                <div className="flex flex-col items-end gap-1">
                  <Pill tone={statusTone(e.status, e.outcome)}>{e.status}{e.outcome ? ` / ${e.outcome}` : ''}</Pill>
                  {e.audit_verdict && <Pill tone={verdictTone(e.audit_verdict)}>AUDIT {e.audit_verdict}</Pill>}
                </div>
              </div>
              <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--color-dim)]">
                <span>state <span className="mono text-[var(--color-text)]">{e.state}</span></span>
                <span>iter <span className="mono text-[var(--color-text)]">{e.iteration}</span></span>
                <span>runs <span className="mono text-[var(--color-text)]">{e.runs_complete}/{e.runs_total}</span></span>
                <span>gates pending <span className="mono text-[var(--color-text)]">{e.gates_pending}/{e.gates_total}</span></span>
                {e.budget.runs != null && (
                  <span>
                    budget{' '}
                    <span className="mono text-[var(--color-text)]">
                      {e.compute_used.runs ?? 0}/{e.budget.runs}
                    </span>
                  </span>
                )}
              </div>
              {e.last_event && (
                <div className="mt-2 truncate text-xs text-[var(--color-dim)]" title={e.last_event}>
                  {e.last_event}
                </div>
              )}
            </Card>
          </Link>
        ))}
      </div>
    </div>
  )
}
