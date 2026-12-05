const BASE = '/api'

async function _fetch<T>(path: string): Promise<T> {
  const res = await fetch(BASE + path)
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(`HTTP ${res.status}: ${text || res.statusText}`)
  }
  return (await res.json()) as T
}

export interface ExperimentSummary {
  repo: string
  name: string
  state: string
  status: string
  outcome: string | null
  iteration: number
  budget: Record<string, number>
  compute_used: Record<string, number>
  runs_total: number
  runs_complete: number
  gates_total: number
  gates_pending: number
  audit_verdict: string | null
  last_event: string
  updated: string
  has_evaluation: boolean
  has_model_card: boolean
}

export interface RunInfo {
  run_id: string
  status: string
  metrics: Record<string, number | string | null>
  wall_seconds: number | null
  config: string | null
  git_sha: string | null
  git_dirty: boolean | null
  seeds: Record<string, number> | null
  gpu: Record<string, unknown> | null
  dataset_refs: { name: string; sha256: string }[] | null
}

export interface GateInfo {
  status: string
  title?: string
  evidence?: string
  note?: string
  updated?: string
}

export interface ExperimentDetail extends ExperimentSummary {
  exp_md: string | null
  evaluation_md: string | null
  audit_md: string | null
  gates: Record<string, GateInfo>
  decision: { outcome: string; note: string; updated: string } | null
  events: string[]
  runs: RunInfo[]
}

export interface RunDetail {
  run_id: string
  status: string
  manifest: Record<string, unknown>
  metrics: Record<string, unknown> | null
  provenance: Record<string, unknown> | null
  config: string | null
  log_tail: string | null
}

export const api = {
  experiments: () => _fetch<ExperimentSummary[]>('/experiments'),
  experiment: (repo: string, name: string) =>
    _fetch<ExperimentDetail>(`/experiments/${encodeURIComponent(repo)}/${encodeURIComponent(name)}`),
  run: (repo: string, name: string, runId: string) =>
    _fetch<RunDetail>(`/experiments/${encodeURIComponent(repo)}/${encodeURIComponent(name)}/runs/${encodeURIComponent(runId)}`),
}
