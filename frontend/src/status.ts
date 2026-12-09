import type { ObjectOutcome, ObjectStatus } from './types'

// The agreed words for the contract's statuses (demo backend README). Only labels: the
// status itself always comes from the run.
const LABEL: Record<ObjectStatus, string> = {
  passed: 'passed',
  passed_needs_review: 'passed, needs sign-off',
  needs_human: 'needs human',
  not_converted: 'not converted',
  error: 'error',
}

export function statusLabel(o: Pick<ObjectOutcome, 'status' | 'blocked_by'>): string {
  if (o.status === 'not_converted' && o.blocked_by.length) return 'blocked'
  return LABEL[o.status] ?? o.status
}

export function statusTone(status: string): 'good' | 'warn' | 'bad' | 'muted' | 'info' {
  switch (status) {
    case 'passed':
    case 'completed':
    case 'verified':
    case 'done':
      return 'good'
    case 'verified_impact_incomplete':
      return 'info'
    case 'still_needs_intervention':
      return 'bad'
    case 'passed_needs_review':
    case 'queued':
    case 'running':
      return 'info'
    case 'needs_human':
    case 'open':
      return 'warn'
    case 'error':
    case 'failed':
      return 'bad'
    default:
      return 'muted'
  }
}

export const STATUS_ORDER: ObjectStatus[] = ['passed', 'passed_needs_review', 'needs_human', 'not_converted', 'error']

/** "procedure:legacy.calc_bonus" -> "calc_bonus" (the id stays the key everywhere). */
export function shortName(objectId: string): string {
  const name = objectId.split(':').slice(1).join(':')
  return name.includes('.') ? name.slice(name.lastIndexOf('.') + 1) : name || objectId
}
