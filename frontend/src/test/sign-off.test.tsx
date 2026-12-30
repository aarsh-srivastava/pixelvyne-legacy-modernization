import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
import { RunPage } from '../pages/RunPage'
import { NOT_TESTED_REASON, shortName } from '../status'
import type { MigrationRun, Run } from '../types'

// Contract 0.9: a table that a statement PixelVyne did not read can have changed ends passed_needs_review.
const TABLE = 'table:legacy.employees'
const VIEWER = 'function:legacy.get_emp_grade'
const WHY = 'Needs sign-off: PixelVyne did not read what can change this table: ALTER TABLE (1.sql line 9).'

function show(tab: string, change: (run: MigrationRun) => void) {
  const result = structuredClone(sample) as unknown as MigrationRun
  change(result)
  vi.spyOn(api, 'getRun').mockResolvedValue({ id: 'r1', project_id: 'p1', status: 'completed',
    created_at: '2026-12-30T05:00:00Z', started_at: null, finished_at: null, error: null, contract_version: '0.9',
    summary: null, job_id: 'j1', stage: 'done', progress: 100, inputs: [], result } as unknown as Run)
  render(<RunPage runId="r1" tab={tab} />)
}

function signOff(run: MigrationRun, id: string) {
  const o = run.objects.find((x) => x.object_id === id)!
  Object.assign(o, { status: 'passed_needs_review', reason: WHY })
  return o
}

afterEach(() => vi.restoreAllMocks())

describe('an object that needs a sign-off because a statement was not read', () => {
  it('a table says so, with the statement', async () => {
    show('objects', (run) => { signOff(run, TABLE) })
    const row = within((await screen.findByText(shortName(TABLE), { selector: 'button' })).closest('tr')!)
    expect(row.getByText('passed, needs sign-off')).toBeInTheDocument()
    expect(row.getByText(WHY)).toBeInTheDocument()
  })

  it('an object without a test keeps that reason beside the missing test', async () => {
    show('objects', (run) => { signOff(run, VIEWER).repair!.final_validation!.tests = [] })
    const row = within((await screen.findByText(shortName(VIEWER), { selector: 'button' })).closest('tr')!)
    expect(row.getByText(`${WHY} ${NOT_TESTED_REASON}`)).toBeInTheDocument()
  })

  it('no tickets does not mean that nothing needs a person', async () => {
    show('tickets', (run) => { run.tickets = []; for (const o of run.objects) o.status = 'passed'; signOff(run, TABLE) })
    expect(await screen.findByText(/No tickets, but 1 object\(s\) still need a person's sign-off/)).toBeInTheDocument()
  })

  it('no tickets and no sign-off: nothing needs a person', async () => {
    show('tickets', (run) => { run.tickets = []; for (const o of run.objects) o.status = 'passed' })
    expect(await screen.findByText('No tickets: nothing needs a person.')).toBeInTheDocument()
  })
})
