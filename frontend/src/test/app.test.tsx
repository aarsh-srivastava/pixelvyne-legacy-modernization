import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
// The committed run fixture, read from the repository (never a copy): built by build_run_fixture.py.
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api, ApiError } from '../api'
import { ProjectPage } from '../pages/ProjectPage'
import { RunPage, POLL_MS } from '../pages/RunPage'
import { TicketView } from '../pages/TicketPage'
import { parse } from '../router'
import { statusLabel } from '../status'
import type { MigrationRun, Run } from '../types'

const RESULT = sample as unknown as MigrationRun

function run(overrides: Partial<Run> = {}): Run {
  return {
    id: 'r1', project_id: 'p1', status: 'completed', created_at: '2026-11-27T05:00:00Z',
    started_at: '2026-11-27T05:00:01Z', finished_at: '2026-11-27T05:00:02Z', error: null,
    contract_version: '0.8', summary: null, job_id: 'j1', stage: 'done', progress: 100,
    inputs: [{ path: 'a.sql', sha256: 'x', size_bytes: 10 }], result: RESULT, ...overrides,
  }
}

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); window.location.hash = '' })

describe('words and links', () => {
  it('uses the agreed status words, and "blocked" only for a blocked object', () => {
    expect(statusLabel({ status: 'passed_needs_review', blocked_by: [] })).toBe('passed, needs sign-off')
    expect(statusLabel({ status: 'not_converted', blocked_by: [] })).toBe('not converted')
    expect(statusLabel({ status: 'not_converted', blocked_by: ['view:legacy.x'] })).toBe('blocked')
  })
  it('reads every screen from the URL', () => {
    expect(parse('#/')).toEqual({ page: 'projects' })
    expect(parse('#/projects/p1')).toEqual({ page: 'project', projectId: 'p1' })
    expect(parse('#/runs/r1/tickets')).toEqual({ page: 'run', runId: 'r1', tab: 'tickets' })
    expect(parse('#/runs/r1/tickets/view%3Alegacy.org_chart'))
      .toEqual({ page: 'ticket', runId: 'r1', objectId: 'view:legacy.org_chart' })
  })
})

describe('the run screen', () => {
  it('shows a completed run as the engine wrote it', async () => {
    vi.spyOn(api, 'getRun').mockResolvedValue(run())
    render(<RunPage runId="r1" tab="objects" />)
    const counts = RESULT.metrics.objects
    for (const [label, n] of [['passed', counts.passed], ['needs human', counts.needs_human]] as const) {
      const tile = (await screen.findAllByText(label, { selector: '.tile-label' }))[0].parentElement!
      expect(within(tile).getByText(String(n))).toBeInTheDocument()
    }
    expect(screen.getByText(/recorded/)).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(RESULT.objects.length + 1)
    expect(screen.getByRole('link', { name: /Download report \(HTML\)/ })).toHaveAttribute(
      'href', '/api/v1/runs/r1/report?format=html')
  })

  it('lists the tickets and links each to its detail', async () => {
    vi.spyOn(api, 'getRun').mockResolvedValue(run())
    render(<RunPage runId="r1" tab="tickets" />)
    for (const t of RESULT.tickets) {
      const name = t.object_id.split('.').pop()!
      expect(await screen.findByRole('link', { name })).toHaveAttribute(
        'href', `#/runs/r1/tickets/${encodeURIComponent(t.object_id)}`)
    }
  })

  it('shows every readiness finding with its file line', async () => {
    vi.spyOn(api, 'getRun').mockResolvedValue(run())
    render(<RunPage runId="r1" tab="readiness" />)
    const first = RESULT.readiness.findings[0]
    expect(await screen.findAllByText(first.code)).not.toHaveLength(0)
    expect(screen.getAllByRole('row')).toHaveLength(RESULT.readiness.findings.length + 1)
  })

  it('follows a running run until it completes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const get = vi.spyOn(api, 'getRun')
      .mockResolvedValueOnce(run({ status: 'running', progress: 40, stage: 'migrating calc_bonus (3 of 8)', result: null }))
      .mockResolvedValue(run())
    render(<RunPage runId="r1" tab="objects" />)
    expect(await screen.findByText(/migrating calc_bonus/)).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40')
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 10) })
    expect(await screen.findByText(/Download report/)).toBeInTheDocument()
    expect(get).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 3) })
    expect(get).toHaveBeenCalledTimes(2)   // a finished run is not polled again
  })

  it("shows a failed run's message as the API wrote it", async () => {
    const message = 'The run stopped unexpectedly (RuntimeError). Nothing was kept; start a new run.'
    vi.spyOn(api, 'getRun').mockResolvedValue(run({ status: 'failed', error: message, result: null }))
    render(<RunPage runId="r1" tab="objects" />)
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
  })
})

describe('the project screen', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getProject').mockResolvedValue({ id: 'p1', name: 'Payroll', source_dialect: 'oracle',
      target_dialect: 'postgresql', status: 'created', created_at: '2026-11-27T05:00:00Z', file_count: 1,
      schema_map_state: 'established', schema_map_blocked_reason: null })
    vi.spyOn(api, 'getSchemaMap').mockResolvedValue({ schema_map: { legacy: 'public' }, version: 1, state: 'established',
      blocked_reason: null, upload_schema: 'legacy' })
    vi.spyOn(api, 'listFiles').mockResolvedValue([{ id: 'f1', path: '01_schema.sql', size_bytes: 2048, sha256: 'x',
      uploaded_at: '2026-11-27T05:00:00Z' }])
    vi.spyOn(api, 'listRuns').mockResolvedValue([])
  })

  it('starts a run and opens it', async () => {
    vi.spyOn(api, 'startRun').mockResolvedValue({ run_id: 'r9', job_id: 'j9', status: 'queued' })
    render(<ProjectPage projectId="p1" />)
    await userEvent.click(await screen.findByRole('button', { name: 'Start migration' }))
    expect(window.location.hash).toBe('#/runs/r9')
  })

  it("shows the API's refusal when a run is already active", async () => {
    const message = 'A migration is already queued or running for this project (run r1).'
    vi.spyOn(api, 'startRun').mockRejectedValue(new ApiError(409, message))
    render(<ProjectPage projectId="p1" />)
    await userEvent.click(await screen.findByRole('button', { name: 'Start migration' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
  })

  it('uploads the chosen files', async () => {
    const upload = vi.spyOn(api, 'upload').mockResolvedValue([])
    render(<ProjectPage projectId="p1" />)
    const file = new File(['CREATE TABLE t (x NUMBER);'], 'b.sql', { type: 'text/plain' })
    await userEvent.upload(await screen.findByLabelText('Choose files'), file)
    expect(upload).toHaveBeenCalledWith('p1', [file])
  })
})

describe('the ticket screen', () => {
  it('shows where, why, how to reproduce and the impact', () => {
    const ticket = RESULT.tickets[0]
    render(<TicketView run={run()} ticket={ticket} />)
    expect(screen.getByText(ticket.ticket_id)).toBeInTheDocument()
    expect(screen.getByText(ticket.route_reason.reason)).toBeInTheDocument()
    for (const sql of ticket.reproduce.oracle_sql) expect(screen.getAllByText(sql).length).toBeGreaterThan(0)
    for (const hint of ticket.hints) expect(screen.getByText(hint.text)).toBeInTheDocument()
  })
})
