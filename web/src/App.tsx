import { NavLink, Route, Routes } from 'react-router-dom'
import Experiments from './pages/Experiments'
import ExperimentDetail from './pages/ExperimentDetail'

export default function App() {
  return (
    <div className="min-h-screen">
      <header className="border-b border-[var(--color-line)] bg-[var(--color-panel)]">
        <div className="mx-auto flex max-w-6xl items-center gap-6 px-6 py-3">
          <span className="text-lg font-bold tracking-tight">
            openharness<span className="text-[var(--color-accent)]">-ml</span>
          </span>
          <nav className="flex gap-4 text-sm">
            <NavLink
              to="/"
              end
              className={({ isActive }) =>
                isActive ? 'text-[var(--color-text)] font-semibold' : 'text-[var(--color-dim)] hover:text-[var(--color-text)]'
              }
            >
              Experiments
            </NavLink>
          </nav>
          <span className="ml-auto text-xs text-[var(--color-dim)]">
            observer dashboard · read-only
          </span>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-6 py-6">
        <Routes>
          <Route path="/" element={<Experiments />} />
          <Route path="/experiments/:repo/:name" element={<ExperimentDetail />} />
        </Routes>
      </main>
    </div>
  )
}
