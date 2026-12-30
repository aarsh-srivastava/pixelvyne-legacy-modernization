import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { ErrorBox } from '../components/ui'
import { asText, parseMap } from '../schemaMap'
import type { SchemaMap } from '../types'

/** For engineers: confirm the stored map with a reason, or write another one. Nothing is filled in for a
 *  project without a map: a suggestion here would be the default that the server no longer has. */
export function SchemaMapPanel({ projectId, onChanged }: { projectId: string; onChanged: () => void }) {
  const [current, setCurrent] = useState<SchemaMap | null>(null)
  const [text, setText] = useState('')
  const [confirmReason, setConfirmReason] = useState('')
  const [editReason, setEditReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const got = await api.getSchemaMap(projectId)
      setCurrent(got)
      setText(asText(got.schema_map))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [projectId])

  useEffect(() => { load() }, [load])

  async function send(event: FormEvent, change: () => Promise<SchemaMap>) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const got = await change()
      setCurrent(got)
      setText(asText(got.schema_map))
      setConfirmReason('')
      setEditReason('')
      onChanged()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (!current) return <div className="card"><h2>Schema map</h2><ErrorBox message={error} /></div>
  const { map, problem } = parseMap(text)
  return (
    <div className="card">
      <h2>Schema map</h2>
      <p className="muted small">Which PostgreSQL schema each Oracle schema becomes. Names without a schema in the uploaded
        files belong to <span className="mono">{current.upload_schema}</span>, which must map to <span className="mono">public</span>.</p>
      <ErrorBox message={error} />
      {error ? <button type="button" className="secondary" onClick={() => { setError(null); load() }}>Reload the map</button> : null}

      {current.schema_map && current.state === 'unverified' ? (
        <form onSubmit={(e) => send(e, () => api.confirmSchemaMap(projectId, current.version, confirmReason.trim()))}>
          <h3>Confirm this map</h3>
          <pre className="code" aria-label="Stored schema map">{asText(current.schema_map)}</pre>
          <label htmlFor="confirm-reason">Why is it right?</label>
          <input id="confirm-reason" value={confirmReason} maxLength={500} onChange={(e) => setConfirmReason(e.target.value)} />
          <div className="row"><button type="submit" disabled={busy || !confirmReason.trim()}>Confirm the map</button></div>
        </form>
      ) : null}

      <form onSubmit={(e) => send(e, () => api.putSchemaMap(projectId, current.version, map, editReason.trim() || null))}>
        <h3>{current.schema_map ? 'Change the map' : 'Set the map'}</h3>
        <label htmlFor="schema-map">One line for each Oracle schema</label>
        <textarea id="schema-map" className="code-input" rows={4} value={text} spellCheck={false}
                  onChange={(e) => setText(e.target.value)} placeholder="ORACLE_SCHEMA = postgres_schema" />
        {problem ? <p className="small" role="note">{problem}</p> : null}
        <label htmlFor="edit-reason">Reason (optional)</label>
        <input id="edit-reason" value={editReason} maxLength={500} onChange={(e) => setEditReason(e.target.value)} />
        <div className="row"><button type="submit" disabled={busy || problem !== null || Object.keys(map).length === 0}>
          Save the map</button></div>
      </form>
    </div>
  )
}
