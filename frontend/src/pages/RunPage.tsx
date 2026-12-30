import { useEffect, useMemo, useState } from 'react'
import { api, type ApiError } from '../api'
import { useProjectName } from '../useProjectName'
import { Badge, Empty, ErrorBox, Progress, Tabs } from '../components/ui'
import { when } from '../format'
import { href } from '../router'
import { NOT_TESTED_LABEL, STATUS_ORDER, deployedWithoutTest, outcomeUnknown, routeLabel, shortName, shownReason, shownStatus, shownUntested, statusLabel } from '../status'
import { FINISHED, type MigrationRun, type ObjectOutcome, type Run } from '../types'

export const POLL_MS = 1500

export function RunPage({ runId, tab }: { runId: string; tab: string }) {
  const [run, setRun] = useState<Run | null>(null)
  const [error, setError] = useState<string | null>(null)
  const projectName = useProjectName(run?.project_id)

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll() {
      try {
        const next = await api.getRun(runId)
        if (stopped) return
        setRun(next)
        setError(null)
        if (!FINISHED.includes(next.status)) timer = setTimeout(poll, POLL_MS)
      } catch (e) {
        if (stopped) return
        setError((e as Error).message)
        if ((e as ApiError).status === 404 || (e as ApiError).status === 422) return   // no such run: stop polling
        timer = setTimeout(poll, POLL_MS * 2)   // keep trying: the server may be restarting
      }
    }
    poll()
    return () => { stopped = true; clearTimeout(timer) }
  }, [runId])

  if (!run) return <section><ErrorBox message={error} />{error ? null : <p className="muted">Loading…</p>}</section>

  const unknown = outcomeUnknown(run.error, run.result?.problems)
  return (
    <section>
      <p className="crumbs"><a href={href.projects()}>Projects</a> / <a href={href.project(run.project_id)}>{projectName ?? 'project'}</a> / run</p>
      <h1>Migration run <Badge status={shownStatus(run.status, run.result?.status, unknown)} /></h1>
      <ErrorBox message={error} />
      <dl className="facts">
        <div><dt>Started</dt><dd>{when(run.started_at ?? run.created_at)}</dd></div>
        <div><dt>Finished</dt><dd>{when(run.finished_at)}</dd></div>
        <div><dt>Files</dt><dd>{run.inputs.length}</dd></div>
        {run.contract_version ? <div><dt>Contract</dt><dd>{run.contract_version}</dd></div> : null}
      </dl>

      {!FINISHED.includes(run.status) ? (
        <div className="card">
          <h2>{run.status === 'queued' ? 'Waiting for a worker' : 'Migrating'}</h2>
          <Progress value={run.progress} label={run.stage} />
        </div>
      ) : null}

      {run.status === 'failed' || run.status === 'cancelled' ? (
        <div className="card"><h2>{unknown ? 'The outcome is not known: look into the target before another run' : `The run ${run.status}`}</h2>
          <ErrorBox message={run.error ?? 'No reason was recorded.'} />
          {unknown ? <p><a className="button secondary" href={`${reportBase(run.id)}html`} download>Download report (HTML)</a></p> : null}</div>
      ) : null}

      {run.status === 'completed' && run.result ? <Result run={run} result={run.result} tab={tab} /> : null}
    </section>
  )
}

function Result({ run, result, tab }: { run: Run; result: MigrationRun; tab: string }) {
  const counts = result.metrics.objects
  const tabs = [
    { id: 'objects', label: `Objects (${result.objects.length})` },
    { id: 'readiness', label: `Readiness (${result.readiness.findings.length})` },
    { id: 'tickets', label: `Tickets (${result.tickets.length})` },
  ]
  return (
    <>
      {result.oracle_answers === 'recorded' ? (
        <div className="notice" role="note">Tested against Oracle's <strong>recorded</strong> answers for the
          sample system (no live Oracle in this environment).</div>
      ) : null}
      {result.status === 'not_run' ? (
        <div className="card"><h2>The target was not ready: nothing was converted</h2>
          <ul>{result.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
      ) : null}
      {result.status === 'failed' ? (
        <div className="card"><h2>{outcomeUnknown(null, result.problems)
          ? 'It is not known whether the tables were migrated: look into the target before another run'
          : 'The migration of the tables failed: nothing was converted'}</h2>
          <ul>{result.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
      ) : null}
      <div className="tiles">
        {STATUS_ORDER.map((s) => (
          <div key={s} className={`tile tone-${s}`}>
            <span className="tile-n">{counts[s] ?? 0}</span>
            <span className="tile-label">{statusLabel({ status: s, blocked_by: [] })}</span>
          </div>
        ))}
      </div>
      <Coverage result={result} />
      <div className="downloads">
        <a className="button" href={`${reportBase(run.id)}html`} download>Download report (HTML)</a>
        <a className="button secondary" href={`${reportBase(run.id)}json`} download>Download run (JSON)</a>
      </div>
      <Tabs tabs={tabs} active={tabs.some((t) => t.id === tab) ? tab : 'objects'} hrefFor={(id) => href.run(run.id, id)} />
      {tab === 'readiness' ? <Readiness result={result} /> : tab === 'tickets' ? <Tickets run={run} result={result} />
        : <Objects run={run} result={result} />}
    </>
  )
}

/** M1: how many deployed objects were tested, from run.metrics (as the downloadable report). */
function Coverage({ result }: { result: MigrationRun }) {
  const { deployed, validated } = result.metrics
  if (deployed === undefined || validated === undefined || !result.objects.some((o) => o.repair)) return null
  const untested = result.objects.filter(deployedWithoutTest)
  return (
    <div className="card" aria-label="Evidence coverage">
      <h2>Evidence coverage</h2>
      <p>{deployed === 0 ? 'No converted object was deployed, so no behaviour was compared with Oracle.'
        : `${validated} of ${deployed} deployed objects were tested (at least one test, final version).`}</p>
      {untested.length ? (
        <div className="notice" role="note"><strong>{untested.length} deployed object(s) were not tested: </strong>
          {untested.map((o) => shortName(o.object_id)).join(', ')}. They compiled and were deployed to PostgreSQL,
          but no test compared their behaviour with Oracle. Compilation and deployment alone do not establish
          behavioural equivalence.</div>
      ) : null}
    </div>
  )
}

function reportBase(runId: string) {
  return api.reportUrl(runId, 'html').replace(/html$/, '')
}

function Objects({ run, result }: { run: Run; result: MigrationRun }) {
  const [filter, setFilter] = useState<string>('all')
  const [open, setOpen] = useState<string | null>(null)
  const ticketed = useMemo(() => new Set(result.tickets.map((t) => t.object_id)), [result])
  const shown = result.objects.filter((o) => filter === 'all' || o.status === filter)
  return (
    <div className="card">
      <div className="row">
        <label htmlFor="status-filter">Show</label>
        <select id="status-filter" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="all">all objects</option>
          {STATUS_ORDER.map((s) => <option key={s} value={s}>{statusLabel({ status: s, blocked_by: [] })}</option>)}
        </select>
      </div>
      <table className="table">
        <thead><tr><th>Object</th><th>Type</th><th>Route</th><th>Status</th><th>Why</th></tr></thead>
        <tbody>{shown.map((o) => (
          <ObjectRow key={o.object_id} o={o} run={run} open={open === o.object_id} hasTicket={ticketed.has(o.object_id)}
                     toggle={() => setOpen(open === o.object_id ? null : o.object_id)} />
        ))}</tbody>
      </table>
      {shown.length === 0 ? <Empty>No objects with that status.</Empty> : null}
    </div>
  )
}

function ObjectRow({ o, run, open, hasTicket, toggle }: { o: ObjectOutcome; run: Run; open: boolean; hasTicket: boolean;
  toggle: () => void }) {
  const code = o.repair?.final_conversion?.target_code
  return (
    <>
      <tr>
        <td><button className="link" onClick={toggle} aria-expanded={open}>{shortName(o.object_id)}</button>
          <div className="muted small mono">{o.object_id}</div></td>
        <td>{o.type}</td>
        <td>{routeLabel(o)}</td>
        <td>{shownUntested(o) ? <Badge status="deployed_not_tested">{NOT_TESTED_LABEL}</Badge>
          : <Badge status={o.status}>{statusLabel(o)}</Badge>}</td>
        <td className="why">{shownReason(o)}
          {hasTicket ? <div><a href={href.ticket(run.id, o.object_id)}>Open ticket</a></div> : null}
          {o.blocked_by.length ? <div className="muted small">blocked by {o.blocked_by.map(shortName).join(', ')}</div> : null}
        </td>
      </tr>
      {open ? (
        <tr className="detail"><td colSpan={5}>
          {o.repair?.final_validation ? (
            <p>Tests: {o.repair.final_validation.passed} passed, {o.repair.final_validation.failed} failed
              ({o.repair.attempts.length} attempt{o.repair.attempts.length === 1 ? '' : 's'}).</p>
          ) : <p className="muted">No test run for this object.</p>}
          {code ? <><h3>PostgreSQL code (deployed to the test database)</h3><pre className="code">{code}</pre></>
            : <p className="muted">No converted code.</p>}
        </td></tr>
      ) : null}
    </>
  )
}

function Readiness({ result }: { result: MigrationRun }) {
  const r = result.readiness
  return (
    <div className="card">
      <p>{r.can_proceed.length} object{r.can_proceed.length === 1 ? '' : 's'} can proceed;
        {' '}{r.cannot_proceed.length} cannot{r.cannot_proceed.length ? `: ${r.cannot_proceed.map(shortName).join(', ')}` : ''}.</p>
      {r.findings.length === 0 ? <Empty>No findings: nothing in the code needs a decision before converting.</Empty> : (
        <table className="table">
          <thead><tr><th>Severity</th><th>Where</th><th>Finding</th></tr></thead>
          <tbody>{r.findings.map((f, i) => (
            <tr key={`${f.object_id}-${f.code}-${i}`}>
              <td><span className={`sev sev-${f.severity}`}>{f.severity.replace(/_/g, ' ')}</span>
                <div className="muted small">{f.code}</div></td>
              <td className="mono small">{f.source_file ?? '—'}{f.line ? `:${f.line}` : ''}<div>{shortName(f.object_id)}</div></td>
              <td className="why">{f.text ? <code className="line">{f.text}</code> : null}<div>{f.detail}</div>
                {f.blocks.length ? <div className="muted small">stops: {f.blocks.map(shortName).join(', ')}</div> : null}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </div>
  )
}

function Tickets({ run, result }: { run: Run; result: MigrationRun }) {
  const signOffs = result.objects.filter((o) => o.status === 'passed_needs_review').length
  if (result.tickets.length === 0) return <div className="card"><Empty>{signOffs === 0
    ? 'No tickets: nothing needs a person.'
    : `No tickets, but ${signOffs} object(s) still need a person's sign-off: see the Objects tab.`}</Empty></div>
  return (
    <div className="card">
      <table className="table">
        <thead><tr><th>Object</th><th>Where</th><th>Why it stopped</th><th>Blocks</th><th>Status</th></tr></thead>
        <tbody>{result.tickets.map((t) => (
          <tr key={t.ticket_id}>
            <td><a href={href.ticket(run.id, t.object_id)}>{shortName(t.object_id)}</a></td>
            <td className="mono small">{t.location.source_file ?? '—'}{t.location.file_line ? `:${t.location.file_line}` : ''}</td>
            <td className="why">{t.route_reason.reason.length > 220 ? `${t.route_reason.reason.slice(0, 220)}…` : t.route_reason.reason}</td>
            <td>{t.blocks.length ? t.blocks.map(shortName).join(', ') : '—'}</td>
            <td><Badge status={t.status} /></td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}
