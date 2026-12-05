import type { ReactNode } from 'react'

export function Pill({ tone, children }: { tone: 'green' | 'amber' | 'red' | 'blue' | 'dim'; children: ReactNode }) {
  const map = {
    green: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
    amber: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
    red: 'bg-red-500/15 text-red-400 border-red-500/30',
    blue: 'bg-sky-500/15 text-sky-400 border-sky-500/30',
    dim: 'bg-zinc-500/15 text-zinc-400 border-zinc-500/30',
  } as const
  return (
    <span className={`inline-block rounded-full border px-2 py-0.5 text-[11px] font-medium ${map[tone]}`}>
      {children}
    </span>
  )
}

export function verdictTone(v: string | null | undefined): 'green' | 'amber' | 'red' | 'dim' {
  if (v === 'PASS') return 'green'
  if (v === 'CONCERNS') return 'amber'
  if (v === 'BLOCK') return 'red'
  return 'dim'
}

export function statusTone(status: string, outcome?: string | null): 'green' | 'amber' | 'red' | 'blue' | 'dim' {
  if (status === 'done') return outcome === 'advance' ? 'green' : 'dim'
  if (status === 'blocked') return 'red'
  if (status === 'running') return 'blue'
  return 'dim'
}

export function Card({ title, children, className = '' }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-xl border border-[var(--color-line)] bg-[var(--color-panel)] p-4 ${className}`}>
      {title && <h3 className="mb-3 text-sm font-semibold text-[var(--color-dim)] uppercase tracking-wide">{title}</h3>}
      {children}
    </section>
  )
}
