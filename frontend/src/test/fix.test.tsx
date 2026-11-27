import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import sample from '../../../backend/tests/fixtures/migration_run_sample.json'
import { api, ApiError } from '../api'
import { FIX_POLL_MS, FixPanel } from '../pages/FixPanel'
import type { Fix, MigrationRun } from '../types'

const TICKET = (sample as unknown as MigrationRun).tickets[0]

function fix(overrides: Partial<Fix> = {}): Fix {
  return { id: 'f1', run_id: 'r1', object_id: TICKET.object_id, ticket_id: TICKET.ticket_id, status: 'queued',
    verdict: null, reason: null, error: null, shown_code: 'CREATE OR REPLACE VIEW org_chart AS …', submitted_by: null,
    result: null, created_at: '2026-11-27T06:00:00Z', finished_at: null, ...overrides }
}

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

it('submits a fix and follows its check to the verdict', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const list = vi.spyOn(api, 'listFixes').mockResolvedValueOnce([])
  const submit = vi.spyOn(api, 'submitFix').mockResolvedValue(fix())
  render(<FixPanel runId="r1" ticket={TICKET} />)
  await userEvent.type(await screen.findByLabelText('Fix code'), 'CREATE OR REPLACE VIEW org_chart AS SELECT 1')
  list.mockResolvedValue([fix({ status: 'done', verdict: 'verified', reason: 'the fix passed its 1 test(s)',
    result: { fix: { final_validation: { passed: 1, failed: 0 } }, retested: [] } })])
  await userEvent.click(screen.getByRole('button', { name: 'Check this fix' }))
  expect(submit).toHaveBeenCalledWith('r1', TICKET.object_id, 'CREATE OR REPLACE VIEW org_chart AS SELECT 1')
  expect(screen.getByRole('button', { name: 'Checking the last fix…' })).toBeDisabled()
  await act(async () => { await vi.advanceTimersByTimeAsync(FIX_POLL_MS + 10) })
  expect(await screen.findByText('verified')).toBeInTheDocument()
  expect(screen.getByText('the fix passed its 1 test(s)')).toBeInTheDocument()
})

it('shows what the re-test found and the API refusal as written', async () => {
  vi.spyOn(api, 'listFixes').mockResolvedValue([fix({ status: 'done', verdict: 'still_needs_intervention',
    reason: 'the fix passed its tests but breaks procedure:legacy.apply_raise (needs_human)',
    result: { fix: null, retested: [{ object_id: 'procedure:legacy.apply_raise', before: 'passed', after: 'needs_human',
      how: 'tested again' }] } })])
  vi.spyOn(api, 'submitFix').mockRejectedValue(new ApiError(409, 'Fixes are checked against a completed run; this one is running.'))
  render(<FixPanel runId="r1" ticket={TICKET} />)
  expect(await screen.findByText('still needs intervention')).toBeInTheDocument()
  expect(screen.getByText(/apply_raise: passed → needs human \(tested again\)/)).toBeInTheDocument()
  await userEvent.type(screen.getByLabelText('Fix code'), 'x')
  await userEvent.click(screen.getByRole('button', { name: 'Check this fix' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Fixes are checked against a completed run')
})
