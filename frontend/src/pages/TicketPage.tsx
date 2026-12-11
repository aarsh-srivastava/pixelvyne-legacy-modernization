import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Empty, ErrorBox } from '../components/ui'
import { href } from '../router'
import { shortName } from '../status'
import { FixPanel } from './FixPanel'
import { useProjectName } from '../useProjectName'
import type { Run, Ticket } from '../types'

export function TicketPage({ runId, objectId }: { runId: string; objectId: string }) {
  const [run, setRun] = useState<Run | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.getRun(runId).then(setRun).catch((e: Error) => setError(e.message))
  }, [runId])

  if (!run) return <section><ErrorBox message={error} />{error ? null : <p className="muted">Loading…</p>}</section>
  const ticket = run.result?.tickets.find((t) => t.object_id === objectId)
  if (!ticket) return <section><ErrorBox message={`This run has no ticket for ${objectId}.`} /></section>
  return <TicketView run={run} ticket={ticket} />
}

export function TicketView({ run, ticket }: { run: Run; ticket: Ticket }) {
  const loc = ticket.location
  const impact = ticket.impact
  const projectName = useProjectName(run.project_id)
  return (
    <section>
      <p className="crumbs"><a href={href.projects()}>Projects</a> / <a href={href.project(run.project_id)}>{projectName ?? 'project'}</a>
        {' / '}<a href={href.run(run.id, 'tickets')}>run</a> / ticket</p>
      <h1>{shortName(ticket.object_id)} <Badge status={ticket.status} /></h1>
      <p className="muted mono small">{ticket.ticket_id}</p>

      <div className="card">
        <h2>Where</h2>
        <p className="mono">{loc.source_file ?? '—'}{loc.file_line ? ` line ${loc.file_line}` : ''}
          {loc.object_line ? ` (line ${loc.object_line} of the object)` : ''}</p>
        {loc.text ? <pre className="code">{loc.text}</pre> : null}
        <p className="muted small">{loc.basis === 'finding' ? 'The line of the first finding.' : 'The line the object starts on.'}</p>
      </div>

      <div className="card">
        <h2>Why it needs a person</h2>
        <p><strong>Route:</strong> {ticket.route_reason.route}</p>
        <p className="why">{ticket.route_reason.reason}</p>
        <p><strong>Attempts:</strong> {ticket.evidence.attempts}
          {ticket.evidence.failing_tests.length ? <> · <strong>Failing tests:</strong> {ticket.evidence.failing_tests.join(', ')}</> : null}</p>
        {ticket.evidence.last_error ? <pre className="code">{ticket.evidence.last_error}</pre> : null}
      </div>

      {ticket.hints.length ? (
        <div className="card">
          <h2>Hints</h2>
          <ul>{ticket.hints.map((h) => <li key={h.rule}><strong>{h.rule.replace(/_/g, ' ').toLowerCase()}:</strong> {h.text}</li>)}</ul>
        </div>
      ) : null}

      <div className="card">
        <h2>Reproduce</h2>
        <div className="grid-2">
          <div><h3>Oracle</h3>{ticket.reproduce.oracle_sql.length ? <pre className="code">{ticket.reproduce.oracle_sql.join('\n')}</pre> : <Empty>—</Empty>}</div>
          <div><h3>PostgreSQL</h3>{ticket.reproduce.postgres_sql.length ? <pre className="code">{ticket.reproduce.postgres_sql.join('\n')}</pre> : <Empty>—</Empty>}</div>
        </div>
      </div>

      <div className="card">
        <h2>Impact</h2>
        {!impact.impact_complete ? (
          <div className="notice warn" role="note">The impact analysis is incomplete: {impact.incomplete_reasons.join('; ')}</div>
        ) : null}
        {ticket.blocks.length ? <p><strong>Blocks in this run:</strong> {ticket.blocks.map(shortName).join(', ')}</p> : null}
        {impact.dependents.length ? (
          <p><strong>Depends on it:</strong> {impact.dependents.map((d) => `${shortName(d.object_id)} (${d.distance} away)`).join(', ')}</p>
        ) : null}
        {impact.fired_by.length ? (
          <><h3>Lines that fire it</h3><ul>{impact.fired_by.map((f) => (
            <li key={`${f.object_id}-${f.line}`} className="mono small">{shortName(f.object_id)} line {f.line}: {f.text}</li>))}</ul></>
        ) : null}
        {impact.references.length ? (
          <><h3>On the failing line</h3><ul>{impact.references.map((r) => (
            <li key={`${r.target}-${r.line}`} className="small">{r.kind} <span className="mono">{r.target}</span>
              {r.target_status ? ` (${r.target_status.replace(/_/g, ' ')})` : ''}</li>))}</ul></>
        ) : null}
        {ticket.causes.length ? (
          <p><strong>Linked:</strong> {ticket.causes.map((c) => `${shortName(c.object_id)} (${c.label})`).join(', ')}</p>
        ) : null}
        {!ticket.blocks.length && !impact.dependents.length && !impact.fired_by.length && !impact.references.length
          && !ticket.causes.length ? <Empty>Nothing else depends on this object.</Empty> : null}
      </div>

      <FixPanel runId={run.id} ticket={ticket} />
    </section>
  )
}
