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
    case 'not_run':
    case 'outcome_unknown':
    case 'open':
    case 'deployed_not_tested':
      return 'warn'
    case 'error':
    case 'failed':
      return 'bad'
    default:
      return 'muted'
  }
}

/** Nobody saw the end of the run, or of its commit: the target may hold the tables. Both texts start with fixed words
 *  (migration_runs.OUTCOME_UNKNOWN, contracts COMMIT_UNKNOWN). */
export function outcomeUnknown(error?: string | null, problems?: string[] | null): boolean {
  return Boolean(error?.startsWith('The outcome of this run is not known')
    || problems?.some((p) => p.startsWith('PostgreSQL did not confirm the commit')))
}

/** A run's badge. A finished job says only that the engine returned; what the run came to is its outcome. */
export function shownStatus(job: string, outcome?: string | null, unknown = false): string {
  if (unknown) return 'outcome_unknown'
  return job === 'completed' && outcome ? outcome : job
}

export const STATUS_ORDER: ObjectStatus[] = ['passed', 'passed_needs_review', 'needs_human', 'not_converted', 'error']

/** QA #8: a run's object counts in the tiles' order, zero counts left out, any status this
 *  screen does not know yet kept at the end. Items are joined with " · " because one agreed
 *  label ("passed, needs sign-off") contains a comma. "—" when there is nothing to show. */
export function summaryText(counts: Record<string, number>): string {
  const known = STATUS_ORDER.filter((s) => counts[s])
  const unknown = Object.keys(counts).filter((s) => counts[s] && !(STATUS_ORDER as string[]).includes(s))
  const items = [...known, ...unknown].map(
    (s) => `${counts[s]} ${statusLabel({ status: s as ObjectStatus, blocked_by: [] })}`)
  return items.length ? items.join(' · ') : '—'
}

/** QA #9a: the planned route, saying so when the Gemini route was planned but Gemini never ran
 *  (no key, a budget of 0, or the object stopped earlier). The route itself is unchanged. */
export function routeLabel(o: Pick<ObjectOutcome, 'route' | 'gemini_calls'>): string {
  return o.route === 'gemini' && !o.gemini_calls?.length ? 'gemini (not called)' : o.route
}

/** "procedure:legacy.calc_bonus" -> "calc_bonus" (the id stays the key everywhere). */
export function shortName(objectId: string): string {
  const name = objectId.split(':').slice(1).join(':')
  return name.includes('.') ? name.slice(name.lastIndexOf('.') + 1) : name || objectId
}

// M1 (as the downloadable report): an object whose final version was deployed but ran no test is
// never shown as passed. Its stored status and the counts stay as the run wrote them.
export const NOT_TESTED_LABEL = 'deployed, not tested'
export const NOT_TESTED_REASON = 'No test ran for this object: it compiled and was deployed, but nothing compared its ' +
  'behaviour with Oracle. Compilation and deployment alone do not establish equivalence.'

// What a stored reason is searched for. The backend writes the same texts (contracts/statuses.py and pipeline.py);
// backend/tests/test_nullable_unique_keys.py fails when the two sides differ.
export const SIGN_OFF = 'Needs sign-off: '
export const TRIGGER_NOTE = '; without what its trigger does: '

/** Why an object has its status. An untested one gets the words above instead of the stored reason, but keeps the part
 *  that names its triggers that did not pass (contracts/pipeline.py, TRIGGER_NOTE). */
export function shownReason(o: Pick<ObjectOutcome, 'repair' | 'status' | 'reason'>): string {
  if (!shownUntested(o)) return o.reason ?? '—'
  if (o.reason?.startsWith(SIGN_OFF)) return untestedReason(o)   // kept whole, so the trigger is in it
  const trigger = o.reason?.split(TRIGGER_NOTE)[1]
  return trigger ? `${NOT_TESTED_REASON} Without what its trigger does: ${trigger}.` : NOT_TESTED_REASON
}

/** Deployed (a version reached PostgreSQL) without a test of the final version: run.metrics' definition. */
export function deployedWithoutTest(o: Pick<ObjectOutcome, 'repair'>): boolean {
  const deployed = o.repair?.last_deployed_version != null
  return deployed && !((o.repair?.final_validation?.tests.length ?? 0) > 0)
}

/** Shown as "deployed, not tested" instead of a pass (needs human and errors keep their own words). */
export function shownUntested(o: Pick<ObjectOutcome, 'repair' | 'status'>): boolean {
  return deployedWithoutTest(o) && (o.status === 'passed' || o.status === 'passed_needs_review')
}

/** Why an object shown as untested is not a pass; what PixelVyne did not read is said first (as the HTML report). */
export function untestedReason(o: Pick<ObjectOutcome, 'reason'>): string {
  return o.reason?.startsWith(SIGN_OFF) ? `${o.reason} ${NOT_TESTED_REASON}` : NOT_TESTED_REASON
}
