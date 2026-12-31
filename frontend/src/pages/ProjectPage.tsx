import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import { Badge, Empty, ErrorBox, ReadOnly } from '../components/ui'
import { useCanWrite } from '../session'
import { bytes, when } from '../format'
import { go, href } from '../router'
import { outcomeUnknown, shownStatus, summaryText } from '../status'
import { SchemaMapPanel } from './SchemaMapPanel'
import type { Project, RunSummary, SourceFileInfo } from '../types'

export function ProjectPage({ projectId }: { projectId: string }) {
  const canWrite = useCanWrite()
  const [project, setProject] = useState<Project | null>(null)
  const [files, setFiles] = useState<SourceFileInfo[]>([])
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState<'upload' | 'start' | null>(null)
  const [dragging, setDragging] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      const [p, f, r] = await Promise.all([api.getProject(projectId), api.listFiles(projectId), api.listRuns(projectId)])
      setProject(p)
      setFiles(f)
      setRuns(r)
    } catch (e) {
      setError((e as Error).message)
    }
  }, [projectId])

  useEffect(() => {
    load()
  }, [load])

  async function upload(chosen: File[]) {
    if (!chosen.length) return
    setBusy('upload')
    setError(null)
    setNotice(null)
    try {
      const added = await api.upload(projectId, chosen)
      setNotice(`Uploaded ${added.length} file${added.length === 1 ? '' : 's'}.`)
      await load()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
      if (input.current) input.current.value = ''
    }
  }

  async function start() {
    setBusy('start')
    setError(null)
    try {
      const run = await api.startRun(projectId)
      go(href.run(run.run_id))
    } catch (e) {
      const err = e as ApiError
      // 409: a run is already queued or running; the message says which. 422: no files.
      setError(err.message)
      setBusy(null)
    }
  }

  if (!project) return <section><ErrorBox message={error} />{error ? null : <p className="muted">Loading…</p>}</section>

  const active = runs.find((r) => r.status === 'queued' || r.status === 'running')
  const blocked = project.schema_map_state !== 'established'     // the server refuses too
  return (
    <section>
      <p className="crumbs"><a href={href.projects()}>Projects</a> / {project.name}</p>
      <h1>{project.name}</h1>
      <ErrorBox message={error} />
      {notice ? <div className="notice" role="status">{notice}</div> : null}
      {canWrite ? null : <ReadOnly />}
      {blocked ? <div className="notice warn" id="map-blocked">{project.schema_map_blocked_reason ??
        'This project has no established schema map, so no run or fix check can start.'}</div> : null}

      <div className="grid-2">
        <div className="card">
          <h2>1. Source files</h2>
          {canWrite ? <div className={dragging ? 'dropzone dragging' : 'dropzone'}
               onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
               onDragLeave={() => setDragging(false)}
               onDrop={(e) => { e.preventDefault(); setDragging(false); upload(Array.from(e.dataTransfer.files)) }}>
            <p>Drop .sql files or a .zip here, or</p>
            <label className="button secondary">
              {busy === 'upload' ? 'Uploading…' : 'Choose files'}
              <input ref={input} type="file" multiple accept=".sql,.zip" hidden aria-label="Choose files"
                     onChange={(e) => upload(Array.from(e.target.files ?? []))} disabled={busy !== null} />
            </label>
            <p className="muted small">Uploading a file with the same name replaces it.</p>
          </div> : null}
          {files.length === 0 ? <Empty>No files uploaded yet.</Empty> : (
            <table className="table compact">
              <thead><tr><th>File</th><th>Size</th><th>Uploaded</th></tr></thead>
              <tbody>{files.map((f) => (
                <tr key={f.id}><td className="mono">{f.path}</td><td>{bytes(f.size_bytes)}</td><td>{when(f.uploaded_at)}</td></tr>
              ))}</tbody>
            </table>
          )}
        </div>

        <div className="card">
          <h2>2. Migrate</h2>
          <p>Converts every function, procedure, view and trigger to PostgreSQL, deploys each to a test
            database, and tests it against Oracle's answers. The files are frozen into the run when it starts.</p>
          {active ? (
            <p>A run is already {active.status}: <a href={href.run(active.id)}>follow it</a>.</p>
          ) : canWrite ? (
            <button onClick={start} disabled={busy !== null || files.length === 0 || blocked}
                    aria-describedby={blocked ? 'map-blocked' : undefined}
                    title={blocked ? project.schema_map_blocked_reason ?? undefined : undefined}>
              {busy === 'start' ? 'Starting…' : 'Start migration'}
            </button>
          ) : null}
          {files.length === 0 && canWrite ? <p className="muted small">Upload the files first.</p> : null}
        </div>
      </div>

      {canWrite ? <SchemaMapPanel projectId={projectId} onChanged={load} /> : null}

      <div className="card">
        <h2>Run history</h2>
        {runs.length === 0 ? <Empty>No runs yet.</Empty> : (
          <table className="table">
            <thead><tr><th>Started</th><th>Status</th><th>Objects</th><th>Tickets</th><th /></tr></thead>
            <tbody>{runs.map((r) => (
              <tr key={r.id}>
                <td>{when(r.created_at)}</td>
                <td><Badge status={shownStatus(r.status, r.summary?.outcome, outcomeUnknown(r.error))} /></td>
                <td>{r.summary ? summaryText(r.summary.objects) : (r.error ?? '—')}</td>
                <td>{r.summary ? r.summary.tickets : '—'}</td>
                <td><a href={href.run(r.id)}>Open</a></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </section>
  )
}
