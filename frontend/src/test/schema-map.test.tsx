import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from '../api'
import { ProjectPage } from '../pages/ProjectPage'
import { parseMap } from '../schemaMap'
import { UserContext } from '../session'
import type { Me, Project, Role, SchemaMap } from '../types'

const as = (role: Role) => ({ children }: { children: ReactNode }) =>
  <UserContext.Provider value={{ email: 'x@example.test', name: 'X', role, auth_enabled: true } as Me}>{children}</UserContext.Provider>
const REASON = { unverified: "This project's schema map is not confirmed.", missing: 'This project has no schema map.' }
const PROJECT = { id: 'p1', name: 'Payroll', file_count: 1, source_dialect: 'oracle', target_dialect: 'postgresql',
  status: 'created', created_at: '2026-12-29T05:00:00Z', schema_map_state: 'established', schema_map_blocked_reason: null } as Project
const MAP: SchemaMap = { schema_map: { legacy: 'public' }, version: 3, state: 'established', blocked_reason: null, upload_schema: 'legacy' }

function show(state: 'established' | 'unverified' | 'missing', role: Role = 'engineer') {
  const reason = state === 'established' ? null : REASON[state]
  const getProject = vi.spyOn(api, 'getProject').mockResolvedValue({ ...PROJECT, schema_map_state: state, schema_map_blocked_reason: reason })
  vi.spyOn(api, 'listFiles').mockResolvedValue([{ id: 'f1', path: 'a.sql', size_bytes: 10, sha256: 'x', uploaded_at: '2026-12-29T05:00:00Z' }])
  vi.spyOn(api, 'listRuns').mockResolvedValue([])
  const getMap = vi.spyOn(api, 'getSchemaMap').mockResolvedValue({ ...MAP, state, blocked_reason: reason,
    schema_map: state === 'missing' ? null : MAP.schema_map })
  render(<ProjectPage projectId="p1" />, { wrapper: as(role) })
  return { getProject, getMap }
}

afterEach(() => vi.restoreAllMocks())

describe('a project whose schema map is not established', () => {
  it.each(['unverified', 'missing'] as const)('%s: says why and disables the run button', async (state) => {
    show(state)
    const button = await screen.findByRole('button', { name: 'Start migration' })
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription(REASON[state])
    expect(screen.getByText(REASON[state])).toBeInTheDocument()
  })

  it('shows a viewer the reason only', async () => {
    const { getMap } = show('unverified', 'viewer')
    expect(await screen.findByText(REASON.unverified)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Schema map' })).toBeNull()
    expect(screen.queryByRole('button', { name: /map/ })).toBeNull()
    expect(getMap).not.toHaveBeenCalled()
  })

  it('is confirmed with a reason and the version that was shown', async () => {
    const { getProject } = show('unverified')
    const confirm = vi.spyOn(api, 'confirmSchemaMap').mockResolvedValue({ ...MAP, version: 4 })
    const button = await screen.findByRole('button', { name: 'Confirm the map' })
    expect(button).toBeDisabled()
    expect(screen.getByLabelText('Stored schema map')).toHaveTextContent('legacy = public')
    await userEvent.type(screen.getByLabelText('Why is it right?'), ' checked with the owner ')
    getProject.mockResolvedValue(PROJECT)
    await userEvent.click(button)
    expect(confirm).toHaveBeenCalledWith('p1', 3, 'checked with the owner')
    expect(await screen.findByRole('button', { name: 'Start migration' })).toBeEnabled()
    expect(screen.queryByText(REASON.unverified)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Confirm the map' })).toBeNull()
  })

  it('missing: nothing is suggested and nothing can be confirmed; a map can be set', async () => {
    show('missing')
    const put = vi.spyOn(api, 'putSchemaMap').mockResolvedValue({ ...MAP, version: 4 })
    const field = await screen.findByLabelText('One line for each Oracle schema')
    expect(field).toHaveValue('')
    expect(screen.queryByRole('button', { name: 'Confirm the map' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Save the map' })).toBeDisabled()
    await userEvent.type(field, 'LEGACY = public\nhr=hr_target')
    await userEvent.click(screen.getByRole('button', { name: 'Save the map' }))
    expect(put).toHaveBeenCalledWith('p1', 3, { LEGACY: 'public', hr: 'hr_target' }, null)
  })

  it("shows the server's refusal and stays blocked", async () => {
    show('unverified')
    vi.spyOn(api, 'confirmSchemaMap').mockRejectedValue(new ApiError(409, 'The schema map changed since version 3 was read.'))
    await userEvent.type(await screen.findByLabelText('Why is it right?'), 'x')
    await userEvent.click(screen.getByRole('button', { name: 'Confirm the map' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('changed since version 3')
    expect(screen.getByRole('button', { name: 'Start migration' })).toBeDisabled()
  })
})

it('an established map can be changed, and the run button works', async () => {
  show('established')
  expect(await screen.findByRole('button', { name: 'Start migration' })).toBeEnabled()
  expect(await screen.findByRole('heading', { name: 'Change the map' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Confirm the map' })).toBeNull()
})

it('a line that is no pair, or a name twice, is refused before an object could lose it', () => {
  expect(parseMap('legacy = public\n\n hr = h ')).toEqual({ map: { legacy: 'public', hr: 'h' }, problem: null })
  expect(parseMap('legacy').problem).toContain('legacy')
  expect(parseMap('a = b = c').problem).not.toBeNull()
  expect(parseMap('hr = a\nhr = b').problem).toContain('twice')
})

it("every problem of a refused map reaches the user, in the API's words", async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { problems: ['One.', 'Two.'] } }), { status: 422 })))
  await expect(api.putSchemaMap('p1', 1, {}, null)).rejects.toThrow('One. Two.')
  vi.unstubAllGlobals()
})
