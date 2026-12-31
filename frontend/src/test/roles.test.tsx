import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
import { FixPanel } from '../pages/FixPanel'
import { ProjectPage } from '../pages/ProjectPage'
import { Projects } from '../pages/Projects'
import { UserContext } from '../session'
import type { Me, MigrationRun, Project, Role } from '../types'

// Live browser QA, 7 Dec: a viewer was offered Create / Upload / Start / Check this fix and only
// learned on clicking that "This needs the engineer role." The backend check is unchanged.
const RESULT = sample as unknown as MigrationRun
const as = (role: Role) => ({ children }: { children: ReactNode }) =>
  <UserContext.Provider value={{ email: 'x@example.test', name: 'X', role, auth_enabled: true } as Me}>{children}</UserContext.Provider>
const PROJECT = { id: 'p1', name: 'Payroll', file_count: 1, source_dialect: 'oracle', target_dialect: 'postgresql',
  created_at: '2026-12-07T05:00:00Z', schema_map_state: 'established', schema_map_blocked_reason: null } as Project

afterEach(() => vi.restoreAllMocks())

function mockProject() {
  vi.spyOn(api, 'getProject').mockResolvedValue(PROJECT)
  vi.spyOn(api, 'listFiles').mockResolvedValue([{ id: 'f1', path: 'a.sql', size_bytes: 10, sha256: 'x', uploaded_at: '2026-12-07T05:00:00Z' }] as never)
  vi.spyOn(api, 'listRuns').mockResolvedValue([])
  vi.spyOn(api, 'getSchemaMap').mockResolvedValue({ schema_map: { legacy: 'public' }, version: 1, state: 'established',
    blocked_reason: null, upload_schema: 'legacy' })
}

describe.each([['viewer', false], ['engineer', true], ['admin', true]] as const)('%s', (role, canWrite) => {
  it(`${canWrite ? 'can' : 'cannot'} create a project`, async () => {
    vi.spyOn(api, 'listProjects').mockResolvedValue([PROJECT])
    render(<Projects />, { wrapper: as(role) })
    await screen.findByRole('link', { name: 'Payroll' })
    expect(screen.queryByRole('button', { name: 'Create project' }) !== null).toBe(canWrite)
    expect(screen.queryByText('Read-only access. This action requires the engineer role.') !== null).toBe(!canWrite)
  })

  it(`${canWrite ? 'can' : 'cannot'} upload and start`, async () => {
    mockProject()
    render(<ProjectPage projectId="p1" />, { wrapper: as(role) })
    await screen.findByRole('heading', { name: 'Payroll' })
    expect(screen.queryByLabelText('Choose files') !== null).toBe(canWrite)
    expect(screen.queryByRole('button', { name: 'Start migration' }) !== null).toBe(canWrite)
    expect(screen.getByRole('heading', { name: 'Run history' })).toBeInTheDocument()   // reading stays
    // one read-only line on the page, not one per hidden action
    expect(screen.queryAllByText('Read-only access. This action requires the engineer role.')).toHaveLength(canWrite ? 0 : 1)
  })

  it(`${canWrite ? 'can' : 'cannot'} submit a fix, and sees the fixes either way`, async () => {
    vi.spyOn(api, 'listFixes').mockResolvedValue([])
    render(<FixPanel runId="r1" ticket={RESULT.tickets[0]} />, { wrapper: as(role) })
    expect(screen.queryByRole('button', { name: 'Check this fix' }) !== null).toBe(canWrite)
    expect(screen.queryAllByRole('note').filter((n) => n.textContent?.startsWith('Read-only access.'))).toHaveLength(canWrite ? 0 : 1)
    expect(screen.getByRole('heading', { name: canWrite ? 'Submit a fix' : 'Fixes' })).toBeInTheDocument()
  })
})
