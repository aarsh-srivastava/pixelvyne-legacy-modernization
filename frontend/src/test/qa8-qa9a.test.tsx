import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
// The committed run fixture, read from the repository (never a copy).
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
import { ProjectPage } from '../pages/ProjectPage'
import { RunPage } from '../pages/RunPage'
import { routeLabel, summaryText } from '../status'
import type { MigrationRun, Run, RunSummary } from '../types'

const RESULT = sample as unknown as MigrationRun

afterEach(() => { vi.restoreAllMocks(); window.location.hash = '' })

describe('QA #8: the run history summary', () => {
  it('lists the counts in the tiles\' order, whatever order the API gives', () => {
    expect(summaryText({ error: 1, needs_human: 1, passed: 13, not_converted: 1, passed_needs_review: 1 }))
      .toBe('13 passed · 1 passed, needs sign-off · 1 needs human · 1 not converted · 1 error')
  })
  it('leaves zero counts out', () => {
    expect(summaryText({ passed: 3, needs_human: 0, error: 0 })).toBe('3 passed')
  })
  it('keeps a status it does not know yet, at the end', () => {
    expect(summaryText({ some_new_status: 2, passed: 1 })).toBe('1 passed · 2 some_new_status')
  })
  it('keeps "passed, needs sign-off" whole between separators', () => {
    const text = summaryText({ passed: 1, passed_needs_review: 2, needs_human: 1 })
    expect(text.split(' · ')).toEqual(['1 passed', '2 passed, needs sign-off', '1 needs human'])
  })
  it('shows a dash when there is nothing to count', () => {
    expect(summaryText({})).toBe('—')
    expect(summaryText({ passed: 0 })).toBe('—')
  })
  it('is what the project page shows for each run', async () => {
    const summary = { objects: { needs_human: 1, passed: 13, passed_needs_review: 1 }, tickets: 1 } as unknown as RunSummary
    vi.spyOn(api, 'getProject').mockResolvedValue({ id: 'p1', name: 'Payroll', source_dialect: 'oracle',
      target_dialect: 'postgresql', status: 'created', created_at: '2026-11-27T05:00:00Z', file_count: 1,
      schema_map_state: 'established', schema_map_blocked_reason: null })
    vi.spyOn(api, 'getSchemaMap').mockResolvedValue({ schema_map: { legacy: 'public' }, version: 1, state: 'established',
      blocked_reason: null, upload_schema: 'legacy' })
    vi.spyOn(api, 'listFiles').mockResolvedValue([])
    vi.spyOn(api, 'listRuns').mockResolvedValue([{ id: 'r1', project_id: 'p1', status: 'completed',
      created_at: '2026-11-27T05:00:00Z', started_at: null, finished_at: null, error: null,
      contract_version: '0.8', summary } as unknown as Run])
    render(<ProjectPage projectId="p1" />)
    expect(await screen.findByText('13 passed · 1 passed, needs sign-off · 1 needs human')).toBeInTheDocument()
  })
})

describe('QA #9a: a Gemini route that never ran', () => {
  it('says "not called" when the route is gemini and there was no call', () => {
    expect(routeLabel({ route: 'gemini', gemini_calls: [] })).toBe('gemini (not called)')
    expect(routeLabel({ route: 'gemini' })).toBe('gemini (not called)')
  })
  it('says just "gemini" when Gemini was called', () => {
    expect(routeLabel({ route: 'gemini', gemini_calls: [{ attempt: 1 }] })).toBe('gemini')
  })
  it('leaves every other route as it is', () => {
    for (const route of ['rules', 'review', 'schema', 'none']) expect(routeLabel({ route, gemini_calls: [] })).toBe(route)
  })
  it('shows org_chart in the sample run as "gemini (not called)"', async () => {
    const org = RESULT.objects.find((o) => o.object_id === 'view:legacy.org_chart')!
    expect(org.route).toBe('gemini')
    expect(org.gemini_calls).toEqual([])
    vi.spyOn(api, 'getRun').mockResolvedValue({ id: 'r1', project_id: 'p1', status: 'completed',
      created_at: '2026-11-27T05:00:00Z', started_at: null, finished_at: null, error: null, contract_version: '0.8',
      summary: null, job_id: 'j1', stage: 'done', progress: 100, inputs: [], result: RESULT } as unknown as Run)
    render(<RunPage runId="r1" tab="objects" />)
    const row = (await screen.findByText('org_chart', { selector: 'button' })).closest('tr')!
    expect(within(row).getByText('gemini (not called)')).toBeInTheDocument()
  })
})
