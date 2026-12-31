// What the API returns. The run itself is the contract's MigrationRun, rendered as it comes:
// the dashboard never keeps its own list of statuses or reshapes the run (agreed rule).

export interface Project {
  id: string
  name: string
  source_dialect: string
  target_dialect: string
  status: string
  created_at: string
  file_count: number
  schema_map_state: SchemaMapState
  /** Why no run or fix check can start, or null. */
  schema_map_blocked_reason: string | null
}

export type SchemaMapState = 'established' | 'unverified' | 'missing'

export interface SchemaMap {
  schema_map: Record<string, string> | null
  version: number
  state: SchemaMapState
  blocked_reason: string | null
  upload_schema: string
}

export interface SourceFileInfo {
  id: string
  path: string
  size_bytes: number
  sha256: string
  uploaded_at: string
}

export type RunState = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
export const FINISHED: RunState[] = ['completed', 'failed', 'cancelled']

export interface RunSummaryCounts {
  outcome: string
  objects: Record<string, number>
  tickets: number
  problems: string[]
}

export interface RunSummary {
  id: string
  project_id: string
  status: RunState
  created_at: string
  started_at: string | null
  finished_at: string | null
  error: string | null
  contract_version: string | null
  summary: RunSummaryCounts | null
}

export interface RunInput {
  path: string
  sha256: string
  size_bytes: number
}

export interface Run extends RunSummary {
  job_id: string | null
  stage: string | null
  progress: number
  inputs: RunInput[]
  result: MigrationRun | null
}

export interface RunCreated {
  run_id: string
  job_id: string | null
  status: RunState
}

// ---- the contract's MigrationRun (0.8 to 0.11, the same fields here): only the fields the screens read

export type ObjectStatus = 'passed' | 'passed_needs_review' | 'needs_human' | 'not_converted' | 'error'

export interface TestOutcome {
  test_id: string
  status: string
  diffs: { path: string; source_value: unknown; target_value: unknown; kind: string }[]
}

export interface ObjectOutcome {
  object_id: string
  type: string
  source_file: string | null
  route: string
  status: ObjectStatus
  reason: string | null
  category: string | null
  blocked_by: string[]
  gemini_calls?: { attempt: number }[]     // in every run's JSON; optional so older runs still type-check
  repair: {
    last_deployed_version?: number | null
    attempts: { version: number; tool: string; compiled_ok: boolean; failing_tests: string[] }[]
    final_conversion: { version: number; tool: string; target_code: string; compiled_ok: boolean } | null
    final_validation: { passed: number; failed: number; tests: TestOutcome[] } | null
  } | null
}

export interface ReadinessFinding {
  severity: string
  code: string
  object_id: string
  source_file: string | null
  line: number | null
  text: string | null
  detail: string
  blocks: string[]
}

export interface ReadinessObject {
  object_id: string
  type: string
  route: string
  source_file: string | null
  line: number | null
  can_proceed: boolean
  blocked_by: string[]
}

export interface Ticket {
  ticket_id: string
  object_id: string
  status: string
  location: { source_file: string | null; file_line: number | null; object_line: number | null; text: string | null; basis: string }
  route_reason: { route: string; reason: string; finding_lines: number[] }
  evidence: { attempts: number; failing_tests: string[]; last_error: string | null }
  blocks: string[]
  reproduce: { oracle_sql: string[]; postgres_sql: string[] }
  impact: {
    references: { line: number; file_line: number | null; target: string; kind: string; text: string; target_status: string | null }[]
    fired_by: { object_id: string; line: number; file_line: number | null; text: string }[]
    dependents: { object_id: string; distance: number }[]
    impact_complete: boolean
    incomplete_reasons: string[]
  }
  causes: { object_id: string; label: string }[]
  hints: { rule: string; text: string }[]
}

export interface MigrationRun {
  contract_version: string
  run_id: string
  status: 'completed' | 'not_run' | 'failed'     // failed: since contract 0.11
  oracle_answers: 'live' | 'recorded'
  engine: string
  objects: ObjectOutcome[]
  problems: string[]
  metrics: { objects: Record<ObjectStatus, number>; deployed?: number; validated?: number }
  readiness: { objects: ReadinessObject[]; findings: ReadinessFinding[]; can_proceed: string[]; cannot_proceed: string[] }
  tickets: Ticket[]
}

// ---- expert fixes (G10 part 2): the verdict is a contract TicketStatus

export interface Retest {
  object_id: string
  before: string
  after: string | null
  how: string
}

export interface Fix {
  id: string
  run_id: string
  object_id: string
  ticket_id: string
  status: 'queued' | 'running' | 'done' | 'failed'
  verdict: 'verified' | 'verified_impact_incomplete' | 'still_needs_intervention' | null
  reason: string | null
  error: string | null
  shown_code: string
  submitted_by: string | null
  result: { fix: { final_validation: { passed: number; failed: number } | null } | null; retested: Retest[] } | null
  created_at: string
  finished_at: string | null
}

// ---- logins

export type Role = 'viewer' | 'engineer' | 'admin'

export interface Me {
  email: string
  name: string
  role: Role
  auth_enabled: boolean
}

export interface UserInfo {
  id: string
  email: string
  name: string
  role: Role
  active: boolean
  created_at: string
}

export interface AuditEventInfo {
  at: string
  actor: string
  action: string
  target_type: string | null
  target_id: string | null
  detail: Record<string, unknown> | null
  ip: string | null
}
