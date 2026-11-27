import { useEffect, useState } from 'react'

/** The screens, addressed by the URL hash, so a link to a run or a ticket can be shared. */
export type Route =
  | { page: 'projects' }
  | { page: 'project'; projectId: string }
  | { page: 'run'; runId: string; tab: string }
  | { page: 'ticket'; runId: string; objectId: string }
  | { page: 'users' }
  | { page: 'audit' }

export function parse(hash: string): Route {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent)
  if (parts[0] === 'admin' && parts[1] === 'users') return { page: 'users' }
  if (parts[0] === 'admin' && parts[1] === 'audit') return { page: 'audit' }
  if (parts[0] === 'projects' && parts[1]) return { page: 'project', projectId: parts[1] }
  if (parts[0] === 'runs' && parts[1] && parts[2] === 'tickets' && parts[3])
    return { page: 'ticket', runId: parts[1], objectId: parts[3] }
  if (parts[0] === 'runs' && parts[1]) return { page: 'run', runId: parts[1], tab: parts[2] ?? 'objects' }
  return { page: 'projects' }
}

export const href = {
  projects: () => '#/',
  users: () => '#/admin/users',
  audit: () => '#/admin/audit',
  project: (id: string) => `#/projects/${encodeURIComponent(id)}`,
  run: (id: string, tab?: string) => `#/runs/${encodeURIComponent(id)}${tab ? `/${tab}` : ''}`,
  ticket: (runId: string, objectId: string) =>
    `#/runs/${encodeURIComponent(runId)}/tickets/${encodeURIComponent(objectId)}`,
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parse(window.location.hash))
  useEffect(() => {
    const onChange = () => setRoute(parse(window.location.hash))
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}

export function go(to: string) {
  window.location.hash = to
}
