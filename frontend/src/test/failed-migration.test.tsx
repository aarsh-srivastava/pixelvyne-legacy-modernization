import { render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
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
})
