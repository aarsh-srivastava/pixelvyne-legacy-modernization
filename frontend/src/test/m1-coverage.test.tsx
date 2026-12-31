import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
// The committed run fixture, read from the repository (never a copy).
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api } from '../api'
import { RunPage } from '../pages/RunPage'
import { NOT_TESTED_LABEL, NOT_TESTED_REASON, shortName } from '../status'
import type { MigrationRun, Run } from '../types'

const SAMPLE = sample as unknown as MigrationRun
const DEPLOYED = SAMPLE.objects.filter((o) => o.repair?.last_deployed_version != null).map((o) => o.object_id)

/** The sample run with the tests of ``ids`` removed (all deployed objects if undefined), as a real
 *  upload is today: deployed, no test, passed_needs_review; metrics.validated counts what is left. */
function untested(ids?: string[]): MigrationRun {
  const run = structuredClone(SAMPLE)
  for (const o of run.objects) {
    if (!o.repair?.final_validation || (ids && !ids.includes(o.object_id))) continue
    o.repair.final_validation.tests = []
    if (o.status === 'passed') o.status = 'passed_needs_review'
  }
  run.metrics.validated = run.objects.filter((o) => o.repair?.last_deployed_version != null
    && (o.repair.final_validation?.tests.length ?? 0) > 0).length
  return run
}

function show(result: MigrationRun) {
  vi.spyOn(api, 'getRun').mockResolvedValue({ id: 'r1', project_id: 'p1', status: 'completed',
    created_at: '2026-11-27T05:00:00Z', started_at: null, finished_at: null, error: null, contract_version: '0.8',
    summary: null, job_id: 'j1', stage: 'done', progress: 100, inputs: [], result } as unknown as Run)
  render(<RunPage runId="r1" tab="objects" />)
}

async function coverage() {
  return within(await screen.findByLabelText('Evidence coverage'))
}

function row(objectId: string) {
  return screen.getByText(shortName(objectId), { selector: 'button' }).closest('tr')!
}

afterEach(() => vi.restoreAllMocks())

describe('M1 on the run page: evidence coverage', () => {
  it('sample 1: every deployed object tested, nothing relabelled', async () => {
    expect(DEPLOYED).toHaveLength(8)
    show(SAMPLE)
    const card = await coverage()
    expect(card.getByText('8 of 8 deployed objects were tested (at least one test, final version).')).toBeInTheDocument()
    expect(card.queryByRole('note')).toBeNull()
    expect(screen.queryByText(NOT_TESTED_LABEL)).toBeNull()
    expect(within(row('procedure:legacy.calc_bonus')).getByText('passed')).toBeInTheDocument()
  })

  it('a real upload with no tests: 0 of 8, every one named, never shown as passed', async () => {
    show(untested())
    const card = await coverage()
    expect(card.getByText('0 of 8 deployed objects were tested (at least one test, final version).')).toBeInTheDocument()
    const note = card.getByRole('note')
    for (const id of DEPLOYED) expect(note).toHaveTextContent(shortName(id))
    expect(note).toHaveTextContent('Compilation and deployment alone do not establish behavioural equivalence.')
    for (const id of DEPLOYED) {
      const r = within(row(id))
      expect(r.getByText(NOT_TESTED_LABEL)).toBeInTheDocument()
      expect(r.getByText(NOT_TESTED_REASON)).toBeInTheDocument()
      expect(r.queryByText(/^passed/)).toBeNull()
    }
  })

  it('an untested view still names its trigger that did not pass', async () => {
    const run = untested()
    const [first, second] = run.objects.filter((o) => DEPLOYED.includes(o.object_id))
    first.reason = 'No test ran; without what its trigger does: trigger:legacy.trg (needs_human) did not pass'
    show(run)
    await coverage()
    expect(row(first.object_id)).toHaveTextContent(
      `${NOT_TESTED_REASON} Without what its trigger does: trigger:legacy.trg (needs_human) did not pass.`)
    expect(row(second.object_id)).not.toHaveTextContent('trigger does')
  })

  it('mixed coverage: only the untested ones are named and relabelled', async () => {
    const two = DEPLOYED.slice(0, 2)
    show(untested(two))
    const card = await coverage()
    expect(card.getByText('6 of 8 deployed objects were tested (at least one test, final version).')).toBeInTheDocument()
    expect(screen.getAllByText(NOT_TESTED_LABEL)).toHaveLength(2)
    for (const id of two) expect(within(row(id)).getByText(NOT_TESTED_LABEL)).toBeInTheDocument()
  })

  it('an object that needs a human keeps its own words', async () => {
    show(untested())
    await coverage()
    expect(within(row('view:legacy.org_chart')).getByText('needs human')).toBeInTheDocument()
  })

  it('nothing deployed: says so instead of 0 of 0', async () => {
    const run = untested()
    run.metrics.deployed = 0
    run.metrics.validated = 0
    for (const o of run.objects) if (o.repair) o.repair.last_deployed_version = null
    show(run)
    expect((await coverage()).getByText(
      'No converted object was deployed, so no behaviour was compared with Oracle.')).toBeInTheDocument()
  })

  it('no card when nothing was converted, or for an older run without the numbers', async () => {
    const bare = structuredClone(SAMPLE)
    for (const o of bare.objects) o.repair = null
    show(bare)
    await screen.findByText('Objects (16)')
    expect(screen.queryByLabelText('Evidence coverage')).toBeNull()
    vi.restoreAllMocks()
    const old = structuredClone(SAMPLE)
    delete old.metrics.deployed
    delete old.metrics.validated
    show(old)
    await screen.findAllByText('Objects (16)')
    expect(screen.queryByLabelText('Evidence coverage')).toBeNull()
  })
})
