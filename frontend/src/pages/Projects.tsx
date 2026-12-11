import { useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { Empty, ErrorBox, ReadOnly } from '../components/ui'
import { useCanWrite } from '../session'
import { when } from '../format'
import { go, href } from '../router'
import type { Project } from '../types'

export function Projects() {
  const canWrite = useCanWrite()
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.listProjects().then(setProjects).catch((e: Error) => setError(e.message))
  }, [])

  async function create(event: FormEvent) {
    event.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    setError(null)
    try {
      const project = await api.createProject(name.trim())
      go(href.project(project.id))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <h1>Projects</h1>
      <p className="lede">A project holds one legacy Oracle system: upload its .sql files, run a migration to
        PostgreSQL, and read what passed, what needs a person, and why.</p>
      {canWrite ? <form className="card row" onSubmit={create}>
        <label htmlFor="project-name">New project</label>
        <input id="project-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120}
               placeholder="e.g. Payroll system" />
        <button type="submit" disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create project'}</button>
      </form> : <ReadOnly />}
      <ErrorBox message={error} />
      {projects === null && !error ? <p className="muted">Loading…</p> : null}
      {projects?.length === 0 ? <Empty>{canWrite ? 'No projects yet. Create one above.' : 'No projects yet.'}</Empty> : null}
      {projects && projects.length > 0 ? (
        <table className="table">
          <thead><tr><th>Name</th><th>Files</th><th>Source → target</th><th>Created</th></tr></thead>
          <tbody>
            {projects.map((p) => (
              <tr key={p.id}>
                <td><a href={href.project(p.id)}>{p.name}</a></td>
                <td>{p.file_count}</td>
                <td>{p.source_dialect} → {p.target_dialect}</td>
                <td>{when(p.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  )
}
