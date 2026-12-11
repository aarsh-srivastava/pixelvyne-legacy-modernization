import fs from 'node:fs'
import { test, expect, uploadSamples, startRunAndWait, shot, unique, cardScrollProblems, fillSecret } from './helpers'
import type { Page } from '@playwright/test'
import { FULL_URL, testUsers } from './env'

// Full-chain environment: Vite 5175 (dev switch OFF) -> backend 18100 (patches 1-8), AUTH_ENABLED=true.
// Test users were generated for this QA database only; passwords are read from a file and never printed.
const USERS = testUsers()

async function signIn(page: Page, who: keyof typeof USERS) {
  await page.goto('/#/')
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  await page.getByLabel('Email').fill(USERS[who].email)
  await fillSecret(page.getByLabel('Password'), USERS[who].password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Projects' })).toBeVisible()
}

const ORG_CHART_FIX = `CREATE OR REPLACE VIEW org_chart AS
WITH RECURSIVE t AS (
  SELECT emp_id, full_name, manager_id, 1 AS depth, ' > ' || full_name AS reporting_line
    FROM employees WHERE manager_id IS NULL
  UNION ALL
  SELECT e.emp_id, e.full_name, e.manager_id, t.depth + 1, t.reporting_line || ' > ' || e.full_name
    FROM employees e JOIN t ON e.manager_id = t.emp_id)
SELECT emp_id, full_name, manager_id, depth, reporting_line FROM t;`

test.describe('full chain: sign-in', () => {
  test('A01 signed-out user sees the sign-in page, not data', async ({ page, log }, info) => {
    await page.goto('/#/')
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Projects' })).toHaveCount(0)
    await expect(page.getByText('dev switch')).toHaveCount(0)
    await shot(page, info, 'A01-sign-in', false)
    info.annotations.push({ type: 'API answers', description: log.failed.join(' | ') })
  })

  test('A02 wrong password: generic message, password cleared', async ({ page }, info) => {
    await page.goto('/#/')
    await page.getByLabel('Email').fill(USERS.viewer.email)
    await page.getByLabel('Password').fill('definitely-wrong-password')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toContainText('The email or password is wrong')
    await expect(page.getByLabel('Password')).toHaveValue('')
    await shot(page, info, 'A02-wrong-password', false)
  })

  test('A03 unknown email gets the same message (no account probing)', async ({ page }) => {
    await page.goto('/#/')
    await page.getByLabel('Email').fill('nobody@example.test')
    await page.getByLabel('Password').fill('definitely-wrong-password')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toContainText('The email or password is wrong')
  })

  test('A04 admin signs in; header shows name, role, Users, Audit, Sign out; session survives refresh', async ({ page, context }, info) => {
    await signIn(page, 'admin')
    const header = page.locator('header.topbar')
    await expect(header).toContainText('QA admin · admin')
    await expect(header.getByRole('link', { name: 'Users' })).toBeVisible()
    await expect(header.getByRole('link', { name: 'Audit' })).toBeVisible()
    const cookies = await context.cookies()
    info.annotations.push({ type: 'session cookie flags', description: cookies.map((c) => `${c.name}: httpOnly=${c.httpOnly} sameSite=${c.sameSite} secure=${c.secure}`).join('; ') })
    expect(cookies.some((c) => c.httpOnly)).toBe(true)
    await page.reload()
    await expect(header).toContainText('QA admin · admin')
    await shot(page, info, 'A04-admin-signed-in', false)
  })

  test('A05 sign out returns to sign-in; Back does not show data', async ({ page }) => {
    await signIn(page, 'admin')
    await page.goto('/#/admin/users')
    await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toBeVisible()
    await page.goto('/#/admin/audit')
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await page.goBack()                          // back to #/admin/users after signing out
    await expect(page).toHaveURL(/#\/admin\/users$/)
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Users' })).toHaveCount(0)
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    const res = await page.request.get('/api/v1/projects')
    expect(res.status()).toBe(401)
  })

  test('A06 viewer: can read, cannot create; admin links hidden', async ({ page }, info) => {
    await signIn(page, 'viewer')
    await expect(page.locator('header.topbar').getByRole('link', { name: 'Users' })).toHaveCount(0)
    if (process.env.PV_FIXES_APPLIED) {
      // With the role patch: the form is not offered; one read-only line instead.
      await expect(page.getByLabel('New project')).toHaveCount(0)
      await expect(page.getByRole('note')).toHaveText('Read-only access. This action requires the engineer role.')
      const res = await page.request.post('/api/v1/projects', { data: { name: 'viewer via API' } })
      expect(res.status(), 'the backend still refuses the viewer').toBe(403)
    } else {
      const formShown = await page.getByLabel('New project').isVisible()
      await page.getByLabel('New project').fill(unique('viewer attempt'))
      await page.getByRole('button', { name: 'Create project' }).click()
      await expect(page.getByRole('alert')).toBeVisible()
      info.annotations.push({ type: 'observed', description: `create form shown to viewer: ${formShown}; message: ${await page.getByRole('alert').innerText()}` })
    }
    await shot(page, info, 'A06-viewer-create-refused', false)
    await page.goto('/#/admin/users')
    await expect(page.getByRole('heading', { name: 'Users' })).toHaveCount(0)
  })

  test('A07 admin Users page: add a user; five wrong passwords lock that user', async ({ page, browser }, info) => {
    await signIn(page, 'admin')
    await page.goto('/#/admin/users')
    await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toBeVisible()
    const email = `qa-lock-${Date.now()}@example.test`
    const pw = 'Qa-' + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2)
    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Name').fill('QA lockout user')
    await fillSecret(page.getByLabel('First password (12+ characters)'), pw)
    await page.getByRole('button', { name: 'Add user' }).click()
    await expect(page.getByRole('cell', { name: email })).toBeVisible()
    await shot(page, info, 'A07-users', false)

    const other = await browser.newPage({ baseURL: FULL_URL })
    for (let i = 0; i < 5; i++) {
      const r = await other.request.post('/api/v1/auth/login', { data: { email, password: 'wrong-password-123' } })
      expect(r.status()).toBe(401)
    }
    const right = await other.request.post('/api/v1/auth/login', { data: { email, password: pw } })
    info.annotations.push({ type: 'right password after 5 wrong', description: `${right.status()} ${await right.text()}` })
    expect(right.status()).toBe(401)
    await other.close()

    await page.goto('/#/admin/audit')
    await expect(page.getByRole('heading', { level: 1, name: 'Audit trail' })).toBeVisible()
    await shot(page, info, 'A07-audit', false)
  })
})

test.describe.serial('full chain: engineer journey and Submit a fix', () => {
  let runId = ''
  const name = unique('Full chain')

  test('F01 engineer creates a project, uploads, runs to completed', async ({ page, log }, info) => {
    await signIn(page, 'engineer')
    await page.getByLabel('New project').fill(name)
    await page.getByRole('button', { name: 'Create project' }).click()
    await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()
    await uploadSamples(page)
    const r = await startRunAndWait(page)
    runId = r.runId
    info.annotations.push({ type: 'statuses', description: r.seen.join(' -> ') })
    await expect(page.locator('.tiles')).toContainText('13')
    await shot(page, info, 'F01-run-completed')
    expect(log.failed.filter((f) => !/^401 GET .*\/auth\/me$/.test(f))).toEqual([])
  })

  test('F02 ticket page loads its fix list without errors', async ({ page, log }) => {
    await signIn(page, 'engineer')
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    await expect(page.getByRole('heading', { level: 2, name: 'Submit a fix' })).toBeVisible()
    await page.waitForLoadState('networkidle')
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(log.failed.filter((f) => !/^401 GET .*\/auth\/me$/.test(f))).toEqual([])
  })

  test('F03 a wrong fix is checked and judged', async ({ page }, info) => {
    await signIn(page, 'engineer')
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    await page.getByLabel('Fix code').fill('CREATE OR REPLACE VIEW org_chart AS SELECT 1 AS emp_id;')
    await page.getByRole('button', { name: 'Check this fix' }).click()
    await expect(page.locator('.fix')).toHaveCount(1)
    const fix = page.locator('.fix').first()
    await expect(fix.locator('.badge')).not.toHaveText(/queued|running/, { timeout: 60_000 })
    info.annotations.push({ type: 'verdict', description: (await fix.innerText()).split('\n').slice(0, 3).join(' | ') })
    await shot(page, info, 'F03-wrong-fix')
  })

  test('F04 a recursive-CTE fix for org_chart is checked', async ({ page }, info) => {
    await signIn(page, 'engineer')
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    await expect(page.locator('.fix')).toHaveCount(1)       // F03's fix
    await page.getByLabel('Fix code').fill(ORG_CHART_FIX)
    await page.getByRole('button', { name: 'Check this fix' }).click()
    await expect(page.locator('.fix')).toHaveCount(2)
    const fix = page.locator('.fix').first()
    await expect(fix.locator('.badge')).not.toHaveText(/queued|running/, { timeout: 60_000 })
    info.annotations.push({ type: 'verdict', description: (await fix.innerText()).split('\n').slice(0, 6).join(' | ') })
    await shot(page, info, 'F04-cte-fix')
    await page.reload()
    await expect(page.locator('.fix')).toHaveCount(2)   // both fixes are kept after refresh
  })

  test('F05 viewer can read the run but not submit a fix', async ({ page }, info) => {
    await signIn(page, 'viewer')
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    if (process.env.PV_FIXES_APPLIED) {
      await expect(page.getByRole('heading', { level: 2, name: 'Fixes' })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Check this fix' })).toHaveCount(0)
      await expect(page.locator('.fix')).toHaveCount(2)            // the engineer's fixes are still listed
      await expect(page.getByRole('note').filter({ hasText: 'Read-only access' })).toHaveText('Read-only access. This action requires the engineer role.')
    } else {
      await page.getByLabel('Fix code').fill('SELECT 1;')
      await page.getByRole('button', { name: 'Check this fix' }).click()
      await expect(page.getByRole('alert')).toBeVisible()
      info.annotations.push({ type: 'message', description: await page.getByRole('alert').innerText() })
    }
  })

  test('F06 reports download when signed in, refused when signed out', async ({ page, browser }) => {
    await signIn(page, 'engineer')
    await page.goto(`/#/runs/${runId}`)
    const [d] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'Download run (JSON)' }).click()])
    expect(JSON.parse(fs.readFileSync(await d.path(), 'utf8'))).toMatchObject({});
    const anon = await browser.newPage({ baseURL: FULL_URL })
    expect((await anon.request.get(`/api/v1/runs/${runId}/report?format=html`)).status()).toBe(401)
    await anon.close()
  })
})

test.describe('full chain: cards do not scroll by accident', () => {
  test('C sign-in, viewer project and ticket, admin users and audit', async ({ page }, info) => {
    const found: string[] = []
    await page.goto('/#/'); await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
    await page.getByLabel('Email').focus()
    found.push(...(await cardScrollProblems(page)).map((f) => `sign-in: ${f}`))
    await signIn(page, 'viewer')
    const projects = await (await page.request.get('/api/v1/projects')).json()
    const p = projects.find((x: { file_count: number }) => x.file_count === 7)
    await page.goto(`/#/projects/${p.id}`); await page.waitForLoadState('networkidle')
    await expect(page.getByRole('note').filter({ hasText: 'Read-only access' })).toHaveCount(1)
    found.push(...(await cardScrollProblems(page)).map((f) => `viewer project: ${f}`))
    await shot(page, info, 'C-viewer-project', false)
    await page.getByRole('button', { name: 'Sign out' }).click()
    await signIn(page, 'admin')
    for (const [label, url] of [['users', '/#/admin/users'], ['audit', '/#/admin/audit']]) {
      await page.goto(url); await page.waitForLoadState('networkidle'); await page.waitForTimeout(300)
      found.push(...(await cardScrollProblems(page)).map((f) => `${label}: ${f}`))
    }
    info.annotations.push({ type: 'cards checked', description: found.length ? found.join(' | ') : 'none scroll by accident' })
    expect(found).toEqual([])
  })
})
