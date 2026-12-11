import fs from 'node:fs'
import path from 'node:path'

// Where the suite finds things. Every value can be set from the environment, so the suite runs
// the same on Windows, Linux, macOS and CI. The defaults suit a checkout where this suite lives in
// <repo>/e2e/ and the two environments run on their usual local ports.

/** Repository root, two levels up from <repo>/e2e/tests/. */
const REPO_ROOT = path.resolve(__dirname, '..', '..')

/** The Oracle sample files the tests upload: the repository's own samples/oracle by default. */
export const SAMPLES = path.resolve(process.env.PV_E2E_SAMPLES_DIR ?? path.join(REPO_ROOT, 'samples', 'oracle'))

/** Demo environment (dev switch ON) and full environment (sign-in ON). */
export const DEMO_URL = process.env.PV_E2E_DEMO_URL ?? 'http://localhost:5173'
export const FULL_URL = process.env.PV_E2E_FULL_URL ?? 'http://localhost:5175'
/** The demo environment's backend, read directly by one test (the OpenAPI check). */
export const DEMO_API_URL = process.env.PV_E2E_DEMO_API_URL ?? 'http://localhost:18000'

/** The .sql files in SAMPLES, sorted. Stops with a clear message instead of running on no samples. */
export function sampleFiles(): string[] {
  if (!fs.existsSync(SAMPLES)) {
    throw new Error(`Oracle samples folder not found: ${SAMPLES}. Set PV_E2E_SAMPLES_DIR to the repository's samples/oracle folder.`)
  }
  const files = fs.readdirSync(SAMPLES).filter((f) => f.endsWith('.sql')).sort().map((f) => path.join(SAMPLES, f))
  if (files.length === 0) throw new Error(`No .sql files in ${SAMPLES}. Set PV_E2E_SAMPLES_DIR to the repository's samples/oracle folder.`)
  return files
}

export type Role = 'admin' | 'engineer' | 'viewer'
export type TestUser = { email: string; password: string }
const ROLES: Role[] = ['admin', 'engineer', 'viewer']

/**
 * Test users for the full environment, from a JSON file that is never committed:
 *   { "admin": { "email": "...", "password": "..." }, "engineer": { ... }, "viewer": { ... } }
 * Checks the shape before any test runs. Error messages name the file and the field, never a password.
 */
export function testUsers(): Record<Role, TestUser> {
  const file = process.env.PV_E2E_USERS_FILE
  if (!file) throw new Error('Set PV_E2E_USERS_FILE to the JSON file with the admin, engineer and viewer test users (never committed).')
  const where = path.resolve(file)
  if (!fs.existsSync(where)) throw new Error(`PV_E2E_USERS_FILE not found: ${where}`)
  let data: unknown
  try {
    data = JSON.parse(fs.readFileSync(where, 'utf8'))
  } catch {
    throw new Error(`PV_E2E_USERS_FILE is not valid JSON: ${where}`)
  }
  return parseTestUsers(data, where)
}

/** The shape check on its own, so it can be tested without a file. */
export function parseTestUsers(data: unknown, where = 'the users file'): Record<Role, TestUser> {
  if (typeof data !== 'object' || data === null || Array.isArray(data)) {
    throw new Error(`${where} must be a JSON object with the keys ${ROLES.join(', ')}.`)
  }
  const record = data as Record<string, unknown>
  const users = {} as Record<Role, TestUser>
  for (const role of ROLES) {
    const user = record[role]
    if (typeof user !== 'object' || user === null) throw new Error(`${where}: "${role}" is missing or not an object.`)
    const { email, password } = user as Record<string, unknown>
    if (typeof email !== 'string' || !email.includes('@')) throw new Error(`${where}: "${role}.email" must be an email address.`)
    if (typeof password !== 'string' || password.length === 0) throw new Error(`${where}: "${role}.password" must be a non-empty string.`)
    users[role] = { email, password }
  }
  return users
}
