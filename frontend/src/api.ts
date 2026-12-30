import type { AuditEventInfo, Fix, Me, Project, Role, Run, RunCreated, RunSummary, SchemaMap, SourceFileInfo, UserInfo } from './types'

const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? ''

/** An API refusal, with the message the API wrote for the user (shown as it is). */
export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(BASE + path, init)
  } catch {
    throw new ApiError(0, 'The server cannot be reached. Check that the PixelVyne API is running.')
  }
  if (response.status === 401 && !path.startsWith('/api/v1/auth/')) {
    window.dispatchEvent(new Event('pv-signed-out'))   // the session ended: App shows the sign-in screen
  }
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
      else if (Array.isArray(body?.detail?.problems)) detail = body.detail.problems.join(' ')
      else if (Array.isArray(body?.detail)) detail = body.detail.map((d: { msg?: string }) => d.msg).join('; ')
    } catch {
      /* not JSON: keep the status line */
    }
    throw new ApiError(response.status, detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

const json = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export const api = {
  me: () => call<Me>('/api/v1/auth/me'),
  login: (email: string, password: string) => call<Me>('/api/v1/auth/login', json({ email, password })),
  logout: () => call<void>('/api/v1/auth/logout', { method: 'POST' }),
  listUsers: () => call<UserInfo[]>('/api/v1/users'),
  createUser: (body: { email: string; name: string; role: Role; password: string }) =>
    call<UserInfo>('/api/v1/users', json(body)),
  changeUser: (id: string, body: { role?: Role; active?: boolean }) =>
    call<UserInfo>(`/api/v1/users/${id}`, { ...json(body), method: 'PATCH' }),
  audit: (limit = 200) => call<AuditEventInfo[]>(`/api/v1/audit?limit=${limit}`),
  listProjects: () => call<Project[]>('/api/v1/projects'),
  getProject: (id: string) => call<Project>(`/api/v1/projects/${id}`),
  createProject: (name: string) => call<Project>('/api/v1/projects', json({ name })),
  getSchemaMap: (id: string) => call<SchemaMap>(`/api/v1/projects/${id}/schema-map`),
  putSchemaMap: (id: string, version: number, schema_map: Record<string, string>, reason: string | null) =>
    call<SchemaMap>(`/api/v1/projects/${id}/schema-map`, { ...json({ version, schema_map, reason }), method: 'PUT' }),
  confirmSchemaMap: (id: string, version: number, reason: string) =>
    call<SchemaMap>(`/api/v1/projects/${id}/schema-map/confirm`, json({ version, reason })),
  listFiles: (id: string) => call<SourceFileInfo[]>(`/api/v1/projects/${id}/files`),
  upload: (id: string, files: File[]) => {
    const form = new FormData()
    files.forEach((f) => form.append('files', f, f.name))
    return call<SourceFileInfo[]>(`/api/v1/projects/${id}/files`, { method: 'POST', body: form })
  },
  startRun: (projectId: string) => call<RunCreated>(`/api/v1/projects/${projectId}/runs`, { method: 'POST' }),
  listRuns: (projectId: string) => call<RunSummary[]>(`/api/v1/projects/${projectId}/runs`),
  getRun: (runId: string) => call<Run>(`/api/v1/runs/${runId}`),
  submitFix: (runId: string, objectId: string, code: string) =>
    call<Fix>(`/api/v1/runs/${runId}/tickets/${encodeURIComponent(objectId)}/fixes`, json({ code })),
  listFixes: (runId: string, objectId: string) =>
    call<Fix[]>(`/api/v1/runs/${runId}/tickets/${encodeURIComponent(objectId)}/fixes`),
  getFix: (fixId: string) => call<Fix>(`/api/v1/fixes/${fixId}`),
  reportUrl: (runId: string, format: 'html' | 'json') => `${BASE}/api/v1/runs/${runId}/report?format=${format}`,
}
