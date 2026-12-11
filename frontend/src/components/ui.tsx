import type { ReactNode } from 'react'
import { statusTone } from '../status'

export function Badge({ status, children }: { status: string; children?: ReactNode }) {
  return <span className={`badge tone-${statusTone(status)}`}>{children ?? status.replace(/_/g, ' ')}</span>
}

export function Progress({ value, label }: { value: number; label?: string | null }) {
  const pct = Math.max(0, Math.min(100, Math.round(value)))
  return (
    <div className="progress" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}
         aria-label={label ?? 'progress'}>
      <div className="progress-bar" style={{ width: `${pct}%` }} />
      <span className="progress-text">{pct}%{label ? ` · ${label}` : ''}</span>
    </div>
  )
}

export function ErrorBox({ message }: { message: string | null }) {
  if (!message) return null
  return <div className="error-box" role="alert">{message}</div>
}

/** Shown to a viewer once per page, where the actions they cannot take would be. Wording agreed with Aarsh, 8 Dec. */
export function ReadOnly() {
  return <p className="notice read-only" role="note">Read-only access. This action requires the engineer role.</p>
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>
}

export function Tabs({ tabs, active, hrefFor }: { tabs: { id: string; label: string }[]; active: string;
  hrefFor: (id: string) => string }) {
  return (
    <nav className="tabs" aria-label="sections">
      {tabs.map((t) => (
        <a key={t.id} href={hrefFor(t.id)} className={t.id === active ? 'tab active' : 'tab'}
           aria-current={t.id === active ? 'page' : undefined}>{t.label}</a>
      ))}
    </nav>
  )
}
