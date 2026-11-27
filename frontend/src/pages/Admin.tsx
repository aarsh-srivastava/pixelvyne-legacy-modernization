import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { Badge, ErrorBox } from '../components/ui'
import { when } from '../format'
import type { AuditEventInfo, Me, Role, UserInfo } from '../types'

const ROLES: Role[] = ['viewer', 'engineer', 'admin']

export function Users({ me }: { me: Me }) {
  const [users, setUsers] = useState<UserInfo[]>([])
  const [error, setError] = useState<string | null>(null)
  const [form, setForm] = useState({ email: '', name: '', role: 'engineer' as Role, password: '' })

  const load = useCallback(() => api.listUsers().then(setUsers).catch((e: Error) => setError(e.message)), [])
  useEffect(() => { load() }, [load])

  async function create(event: FormEvent) {
    event.preventDefault()
    setError(null)
    try {
      await api.createUser(form)
      setForm({ email: '', name: '', role: 'engineer', password: '' })
      await load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  async function change(user: UserInfo, body: { role?: Role; active?: boolean }) {
    setError(null)
    try {
      await api.changeUser(user.id, body)
      await load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <section>
      <h1>Users</h1>
      <ErrorBox message={error} />
      <form className="card grid-form" onSubmit={create}>
        <h2>Add a user</h2>
        <label htmlFor="u-email">Email</label>
        <input id="u-email" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} required />
        <label htmlFor="u-name">Name</label>
        <input id="u-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
        <label htmlFor="u-role">Role</label>
        <select id="u-role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
          {ROLES.map((r) => <option key={r}>{r}</option>)}
        </select>
        <label htmlFor="u-password">First password (12+ characters)</label>
        <input id="u-password" type="password" autoComplete="new-password" minLength={12} value={form.password}
               onChange={(e) => setForm({ ...form, password: e.target.value })} required />
        <div><button type="submit">Add user</button></div>
      </form>
      <table className="table">
        <thead><tr><th>Email</th><th>Name</th><th>Role</th><th>Status</th><th /></tr></thead>
        <tbody>{users.map((u) => (
          <tr key={u.id}>
            <td>{u.email}</td><td>{u.name}</td>
            <td><select aria-label={`role of ${u.email}`} value={u.role} disabled={u.email === me.email}
                        onChange={(e) => change(u, { role: e.target.value as Role })}>
              {ROLES.map((r) => <option key={r}>{r}</option>)}</select></td>
            <td><Badge status={u.active ? 'completed' : 'cancelled'}>{u.active ? 'active' : 'deactivated'}</Badge></td>
            <td>{u.email === me.email ? <span className="muted small">you</span> : (
              <button className="secondary" onClick={() => change(u, { active: !u.active })}>
                {u.active ? 'Deactivate' : 'Reactivate'}</button>)}</td>
          </tr>
        ))}</tbody>
      </table>
    </section>
  )
}

export function Audit() {
  const [events, setEvents] = useState<AuditEventInfo[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.audit().then(setEvents).catch((e: Error) => setError(e.message)) }, [])
  return (
    <section>
      <h1>Audit trail</h1>
      <p className="lede">Every sign-in and every change, newest first.</p>
      <ErrorBox message={error} />
      <table className="table">
        <thead><tr><th>When</th><th>Who</th><th>What</th><th>On</th><th>From</th></tr></thead>
        <tbody>{events.map((e, i) => (
          <tr key={`${e.at}-${i}`}>
            <td>{when(e.at)}</td><td>{e.actor}</td><td>{e.action.replace(/_/g, ' ')}</td>
            <td className="mono small">{e.target_type ? `${e.target_type} ${e.target_id ?? ''}` : '—'}</td>
            <td className="mono small">{e.ip ?? '—'}</td>
          </tr>
        ))}</tbody>
      </table>
    </section>
  )
}
