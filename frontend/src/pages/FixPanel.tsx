import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { Badge, ErrorBox, ReadOnly } from '../components/ui'
import { useCanWrite } from '../session'
import { when } from '../format'
import { shortName } from '../status'
import type { Fix, Ticket } from '../types'

export const FIX_POLL_MS = 1500

const VERDICT: Record<string, string> = {
  verified: 'verified',
  verified_impact_incomplete: 'verified, impact incomplete',
  still_needs_intervention: 'still needs intervention',
}

/** Submit an expert fix for the ticket and follow its check (G10 part 2). */
export function FixPanel({ runId, ticket }: { runId: string; ticket: Ticket }) {
  const canWrite = useCanWrite()
  const [fixes, setFixes] = useState<Fix[]>([])
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setFixes(await api.listFixes(runId, ticket.object_id))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [runId, ticket.object_id])

  useEffect(() => { load() }, [load])

  const pending = fixes.some((f) => f.status === 'queued' || f.status === 'running')
  useEffect(() => {
    if (!pending) return
    const timer = setTimeout(load, FIX_POLL_MS)
    return () => clearTimeout(timer)
  }, [pending, fixes, load])

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const fix = await api.submitFix(runId, ticket.object_id, code)
      setFixes((prev) => [fix, ...prev])
      setCode('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card">
      <h2>{canWrite ? 'Submit a fix' : 'Fixes'}</h2>
      <p className="muted small">The PostgreSQL code that creates <span className="mono">{shortName(ticket.object_id)}</span>.
        It is deployed through the same restricted deployer and judged by the same tests; everything that depends
        on it is tested again. The run itself does not change.</p>
      {canWrite ? <form onSubmit={submit}>
        <label htmlFor="fix-code" className="sr-only">Fix code</label>
        <textarea id="fix-code" className="code-input" rows={10} value={code} spellCheck={false}
                  onChange={(e) => setCode(e.target.value)} placeholder="CREATE OR REPLACE …" />
        <div className="row"><button type="submit" disabled={busy || pending || !code.trim()}>
          {busy ? 'Submitting…' : pending ? 'Checking the last fix…' : 'Check this fix'}</button></div>
      </form> : <ReadOnly />}
      <ErrorBox message={error} />
      {fixes.length ? <h3>Fixes for this ticket</h3> : null}
      {fixes.map((f) => (
        <div key={f.id} className="fix">
          <div className="row">
            <Badge status={f.verdict ?? f.status}>{f.verdict ? VERDICT[f.verdict] ?? f.verdict : f.status}</Badge>
            <span className="muted small">submitted {when(f.created_at)}{f.submitted_by ? ` by ${f.submitted_by}` : ''}</span>
          </div>
          {f.reason ? <p>{f.reason}</p> : null}
          {f.error ? <ErrorBox message={f.error} /> : null}
          {f.result?.retested.length ? (
            <ul className="small">{f.result.retested.map((r) => (
              <li key={r.object_id}>{shortName(r.object_id)}: {r.before.replace(/_/g, ' ')} → {r.after ? r.after.replace(/_/g, ' ') : '—'} ({r.how})</li>
            ))}</ul>
          ) : null}
          <details><summary className="small">Code as submitted (credentials hidden)</summary><pre className="code">{f.shown_code}</pre></details>
        </div>
      ))}
    </div>
  )
}
