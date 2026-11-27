import { ProjectPage } from './pages/ProjectPage'
import { Projects } from './pages/Projects'
import { RunPage } from './pages/RunPage'
import { TicketPage } from './pages/TicketPage'
import { href, useRoute } from './router'

export default function App() {
  const route = useRoute()
  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href={href.projects()}>PixelVyne</a>
        <span className="tagline">Oracle → PostgreSQL migration</span>
      </header>
      <main className="content">
        {route.page === 'project' ? <ProjectPage key={route.projectId} projectId={route.projectId} />
          : route.page === 'run' ? <RunPage key={route.runId} runId={route.runId} tab={route.tab} />
          : route.page === 'ticket' ? <TicketPage key={`${route.runId}/${route.objectId}`} runId={route.runId} objectId={route.objectId} />
          : <Projects />}
      </main>
    </div>
  )
}
