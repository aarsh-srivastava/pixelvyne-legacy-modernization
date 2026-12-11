import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api, ApiError } from '../api'
import { RunPage, POLL_MS } from '../pages/RunPage'
import { TicketView } from '../pages/TicketPage'
import type { MigrationRun, Project, Run } from '../types'

// Live browser QA, 7 Dec: breadcrumbs said "project" / "run", and a missing run was polled forever.
const RESULT = sample as unknown as MigrationRun
const RUN = {
  id: 'r1', project_id: 'p1', status: 'completed', created_at: '2026-11-27T05:00:00Z',
  started_at: '2026-11-27T05:00:01Z', finished_at: '2026-11-27T05:00:02Z', error: null,
  contract_version: '0.8', summary: null, job_id: 'j1', stage: 'done', progress: 100,
  inputs: [], result: RESULT,
} as Run
const PROJECT = { id: 'p1', name: 'Payroll system' } as Project

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

describe('breadcrumbs', () => {
  it('names the project on the run page', async () => {
    vi.spyOn(api, 'getRun').mockResolvedValue(RUN)
    vi.spyOn(api, 'getProject').mockResolvedValue(PROJECT)
    render(<RunPage runId="r1" tab="objects" />)
    expect(await screen.findByRole('link', { name: 'Payroll system' })).toHaveAttribute('href', '#/projects/p1')
  })

  it('names the project on the ticket page', async () => {
    vi.spyOn(api, 'getProject').mockResolvedValue(PROJECT)
    vi.spyOn(api, 'listFixes').mockResolvedValue([])
    render(<TicketView run={RUN} ticket={RESULT.tickets[0]} />)
    expect(await screen.findByRole('link', { name: 'Payroll system' })).toBeInTheDocument()
  })

  it('falls back to "project" when the name cannot be read', async () => {
    vi.spyOn(api, 'getRun').mockResolvedValue(RUN)
    vi.spyOn(api, 'getProject').mockRejectedValue(new ApiError(500, 'boom'))
    render(<RunPage runId="r1" tab="objects" />)
    expect(await screen.findByRole('link', { name: 'project' })).toBeInTheDocument()
  })
})

describe('a run that does not exist', () => {
  it('shows the error once and stops asking', async () => {
    vi.useFakeTimers()
    const get = vi.spyOn(api, 'getRun').mockRejectedValue(new ApiError(404, 'Run not found'))
    render(<RunPage runId="nope" tab="objects" />)
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 10) })
    expect(screen.getByText('Run not found')).toBeInTheDocument()
    expect(get).toHaveBeenCalledTimes(1)
  })
})
