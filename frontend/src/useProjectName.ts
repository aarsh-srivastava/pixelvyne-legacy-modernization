import { useEffect, useState } from 'react'
import { api } from './api'

/** The project's name for breadcrumbs; undefined until loaded (or if it cannot be read). */
export function useProjectName(projectId: string | undefined) {
  const [name, setName] = useState<string>()
  useEffect(() => {
    if (!projectId) return
    api.getProject(projectId).then((p) => setName(p.name)).catch(() => undefined)
  }, [projectId])
  return name
}
