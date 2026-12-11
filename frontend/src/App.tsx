import { useEffect, useState } from 'react'
import { api, ApiError } from './api'
import { ErrorBox } from './components/ui'
import { Audit, Users } from './pages/Admin'
import { Login } from './pages/Login'
import { ProjectPage } from './pages/ProjectPage'
import { Projects } from './pages/Projects'
import { RunPage } from './pages/RunPage'
import { TicketPage } from './pages/TicketPage'
import { href, useRoute } from './router'
import { UserContext } from './session'
import type { Me } from './types'

export default function App() {
  const route = useRoute()
  const [me, setMe] = useState<Me | null | 'signed-out'>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.me().then(setMe).catch((e: ApiError) => (e.status === 401 ? setMe('signed-out') : setError(e.message)))
    const signedOut = () => setMe('signed-out')
    window.addEventListener('pv-signed-out', signedOut)
    return () => window.removeEventListener('pv-signed-out', signedOut)
  }, [])

  async function signOut() {
    await api.logout().catch(() => undefined)
    setMe('signed-out')
  }

  const user = me && me !== 'signed-out' ? me : null
  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href={href.projects()}>PixelVyne</a>
        <span className="tagline">Oracle → PostgreSQL migration</span>
        {user ? (
          <span className="who">
            {user.role === 'admin' && user.auth_enabled ? <><a href={href.users()}>Users</a><a href={href.audit()}>Audit</a></> : null}
            {user.auth_enabled ? <>
              <span>{user.name} · {user.role}</span>
              <button className="link light" onClick={signOut}>Sign out</button>
            </> : <span className="local">local mode: no sign-in</span>}
          </span>
        ) : null}
      </header>
      <main className="content"><UserContext.Provider value={user}>
        <ErrorBox message={error} />
        {me === 'signed-out' ? <Login onSignedIn={setMe} />
          : !user ? (error ? null : <p className="muted">Loading…</p>)
          : route.page === 'project' ? <ProjectPage key={route.projectId} projectId={route.projectId} />
          : route.page === 'run' ? <RunPage key={route.runId} runId={route.runId} tab={route.tab} />
          : route.page === 'ticket' ? <TicketPage key={`${route.runId}/${route.objectId}`} runId={route.runId} objectId={route.objectId} />
          : route.page === 'users' && user.role === 'admin' ? <Users me={user} />
          : route.page === 'audit' && user.role === 'admin' ? <Audit />
          : <Projects />}
      </UserContext.Provider></main>
    </div>
  )
}
