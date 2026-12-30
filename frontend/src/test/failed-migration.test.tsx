import { render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
import { ProjectPage } from '../pages/ProjectPage'
import { RunPage } from '../pages/RunPage'
import type { MigrationRun, Run } from '../types'

afterEach(() => vi.restoreAllMocks())

// Contract 0.11: the job completed, but creating the tables failed. The page must not look like a success.
it('says that the migration of the tables failed, and why', async () => {
  const result = structuredClone(sample) as unknown as MigrationRun
  Object.assign(result, { status: 'failed', problems: ['PostgreSQL stopped the migration (SQLSTATE 23503)'] })
  vi.spyOn(api, 'getRun').mockResolvedValue({ id: 'r1', project_id: 'p1', status: 'completed',
    created_at: '2026-12-30T05:00:00Z', started_at: null, finished_at: null, error: null, contract_version: '0.11',
    summary: null, job_id: 'j1', stage: 'done', progress: 100, inputs: [], result } as unknown as Run)
  render(<RunPage runId="r1" tab="objects" />)
  expect(await screen.findByText('The migration of the tables failed: nothing was converted')).toBeInTheDocument()
  expect(screen.getByText(/SQLSTATE 23503/)).toBeInTheDocument()
  expect(screen.queryByText(/target was not ready/)).toBeNull()
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Migration run failed')
})

it.each([['failed', 'failed', 'tone-bad'], ['not_run', 'not run', 'tone-warn'], ['completed', 'completed', 'tone-good']])(
  'shows a finished job whose run ended %s that way in the history', async (outcome, words, tone) => {
    vi.spyOn(api, 'getProject').mockResolvedValue({ id: 'p1', name: 'Payroll', source_dialect: 'oracle',
      target_dialect: 'postgresql', status: 'created', created_at: '2026-12-30T05:00:00Z', file_count: 1,
      schema_map_state: 'established', schema_map_blocked_reason: null })
    vi.spyOn(api, 'getSchemaMap').mockResolvedValue({ schema_map: { legacy: 'public' }, version: 1, state: 'established',
      blocked_reason: null, upload_schema: 'legacy' })
    vi.spyOn(api, 'listFiles').mockResolvedValue([])
    vi.spyOn(api, 'listRuns').mockResolvedValue([{ id: 'r1', project_id: 'p1', status: 'completed',
      created_at: '2026-12-30T05:00:00Z', started_at: null, finished_at: null, error: null, contract_version: '0.11',
      summary: { outcome, objects: {}, tickets: 0, problems: [] } } as unknown as Run])
    render(<ProjectPage projectId="p1" />)
    expect(await screen.findByText(words)).toHaveClass(tone)
  })
