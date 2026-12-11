import fs from 'node:fs'
import { test, expect, createProject, uploadSamples, startRunAndWait, shot, unique, SAMPLE_FILES } from './helpers'

// Critical journey on the demo environment (dev switch ON, demo backend 18000). Serial: each step uses the last.
test.describe.serial('demo: core migration journey', () => {
  const name = unique('Journey')
  let projectId = ''
  let runId = ''

  test('J01 projects page renders with dev-switch label and table', async ({ page, log }, info) => {
    await page.goto('/#/')
    await expect(page.getByRole('heading', { level: 1, name: 'Projects' })).toBeVisible()
    await expect(page.getByText('dev switch: no sign-in check')).toBeVisible()
    await expect(page.getByText('Oracle → PostgreSQL migration')).toBeVisible()
    // A fresh database has no projects yet: the page then shows its empty state instead of the table.
    const table = page.locator('table.table thead')
    await expect(table.or(page.getByText('No projects yet. Create one above.'))).toBeVisible()
    if (await table.count()) await expect(table).toContainText('Name')
    await shot(page, info, 'J01-projects')
    expect(log.failed, 'no API failures').toEqual([])
    expect(log.console.filter((c) => c.startsWith('[error]') || c.startsWith('[pageerror]'))).toEqual([])
  })

  test('J02 create button disabled for empty and whitespace names', async ({ page }) => {
    await page.goto('/#/')
    const button = page.getByRole('button', { name: 'Create project' })
    await expect(button).toBeDisabled()
    await page.getByLabel('New project').fill('    ')
    await expect(button).toBeDisabled()
    await expect(page.getByLabel('New project')).toHaveAttribute('maxlength', '120')
  })

  test('J03 create project, land on detail page with empty states', async ({ page, log }, info) => {
    projectId = await createProject(page, name)
    await expect(page.locator('p.crumbs')).toHaveText(`Projects / ${name}`)
    await expect(page.getByText('No files uploaded yet.')).toBeVisible()
    await expect(page.getByText('No runs yet.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Start migration' })).toBeDisabled()
    await expect(page.getByText('Upload the files first.')).toBeVisible()
    await shot(page, info, 'J03-new-project')
    await page.locator('p.crumbs').getByRole('link', { name: 'Projects' }).click()
    await expect(page.getByRole('link', { name })).toBeVisible()
    expect(log.failed).toEqual([])
  })

  test('J04 upload the 7 sample files', async ({ page, log }, info) => {
    await page.goto(`/#/projects/${projectId}`)
    await uploadSamples(page)
    await expect(page.locator('table.compact tbody tr')).toHaveCount(SAMPLE_FILES.length)
    await expect(page.getByRole('button', { name: 'Start migration' })).toBeEnabled()
    await shot(page, info, 'J04-uploaded')
    await page.goto('/#/')
    await expect(page.getByRole('row', { name: new RegExp(name) })).toContainText(String(SAMPLE_FILES.length))
    expect(log.failed).toEqual([])
  })

  test('J05 start a run and follow it to completed', async ({ page, log }, info) => {
    await page.goto(`/#/projects/${projectId}`)
    const r = await startRunAndWait(page)
    runId = r.runId
    info.annotations.push({ type: 'statuses seen by the UI poll', description: r.seen.join(' -> ') })
    expect(r.seen.at(-1)).toBe('completed')
    await expect(page.getByRole('note')).toContainText("recorded")
    await expect(page.locator('dl.facts')).toContainText('0.8')
    const tile = (label: string) => page.locator('.tile', { has: page.locator('.tile-label', { hasText: new RegExp(`^${label}$`) }) }).locator('.tile-n')
    await expect(tile('passed')).toHaveText('13')
    await expect(tile('passed, needs sign-off')).toHaveText('1')
    await expect(tile('needs human')).toHaveText('1')
    await expect(tile('not converted')).toHaveText('1')
    await expect(tile('error')).toHaveText('0')
    await shot(page, info, 'J05-run-completed')
    expect(log.failed).toEqual([])
  })

  test('J06 objects tab: 16 rows, expand detail, filter, empty filter', async ({ page }, info) => {
    await page.goto(`/#/runs/${runId}`)
    await expect(page.getByRole('link', { name: 'Objects (16)' })).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('table.table > tbody > tr:not(.detail)')).toHaveCount(16)
    const first = page.locator('button.link').first()
    await first.click()
    await expect(first).toHaveAttribute('aria-expanded', 'true')
    await expect(page.locator('tr.detail')).toContainText(/Tests:|No test run/)
    await shot(page, info, 'J06-object-expanded', false)
    await page.getByLabel('Show').selectOption('needs_human')
    await expect(page.locator('table.table > tbody > tr:not(.detail)')).toHaveCount(1)
    await page.getByLabel('Show').selectOption('error')
    await expect(page.getByText('No objects with that status.')).toBeVisible()
  })

  test('J07 readiness tab lists findings and is addressable by URL', async ({ page }, info) => {
    await page.goto(`/#/runs/${runId}`)
    await page.getByRole('link', { name: /^Readiness/ }).click()
    await expect(page).toHaveURL(new RegExp(`#/runs/${runId}/readiness$`))
    await expect(page.getByText(/objects? can proceed/)).toBeVisible()
    await shot(page, info, 'J07-readiness')
  })

  test('J08 tickets tab and ticket page', async ({ page }, info) => {
    await page.goto(`/#/runs/${runId}/tickets`)
    const rows = page.locator('table.table tbody tr')
    await expect(rows).toHaveCount(1)
    await rows.first().getByRole('link').click()
    await expect(page).toHaveURL(/\/tickets\//)
    await expect(page.getByRole('heading', { level: 2, name: 'Why it needs a person' })).toBeVisible()
    await expect(page.getByRole('heading', { level: 2, name: 'Submit a fix' })).toBeVisible()
    await shot(page, info, 'J08-ticket')
  })

  test('J09 HTML and JSON report downloads', async ({ page }) => {
    await page.goto(`/#/runs/${runId}`)
    const [html] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'Download report (HTML)' }).click()])
    const htmlText = fs.readFileSync(await html.path(), 'utf8') as string
    expect(htmlText).toMatch(/<html/i)
    test.info().annotations.push({ type: 'html download filename', description: html.suggestedFilename() })
    const [json] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'Download run (JSON)' }).click()])
    const body = JSON.parse(fs.readFileSync(await json.path(), 'utf8'))
    expect(body.objects ?? body.result?.objects).toHaveLength(16)
    test.info().annotations.push({ type: 'json download filename', description: json.suggestedFilename() })
  })

  test('J10 refresh and back/forward keep the place', async ({ page }) => {
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.reload()
    await expect(page.getByRole('link', { name: /^Tickets/ })).toHaveAttribute('aria-current', 'page')
    await page.getByRole('link', { name: /^Readiness/ }).click()
    await page.goBack()
    await expect(page).toHaveURL(/\/tickets$/)
    await page.goForward()
    await expect(page).toHaveURL(/\/readiness$/)
    await page.goto(`/#/projects/${projectId}`)
    await page.reload()
    await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()
    await expect(page.locator('.card', { hasText: 'Run history' }).locator('tbody tr')).toHaveCount(1)
  })

  test('J11 run-page breadcrumb names the project (fixed by patch 09; unset PV_FIXES_APPLIED expects the old bug)', async ({ page }, info) => {
    test.fail(!process.env.PV_FIXES_APPLIED, 'RunPage.tsx:39 hard-codes the word "project" in the breadcrumb')
    await page.goto(`/#/runs/${runId}`)
    await shot(page, info, 'J11-breadcrumb', false)
    await expect(page.locator('p.crumbs')).toContainText(name)
  })

  test('J12 ticket-page breadcrumb names the project (fixed by patch 09; unset PV_FIXES_APPLIED expects the old bug)', async ({ page }) => {
    test.fail(!process.env.PV_FIXES_APPLIED, 'TicketPage.tsx hard-codes "project" and "run" in the breadcrumb')
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    await expect(page.locator('p.crumbs')).toContainText(name)
  })

  // Updated 9 Dec for the PR re-run: the demo backend now runs main's code, which HAS the fix API, so the old
  // J13 ("[DEMO GAP]": listing fixes 404s) no longer describes it. J13 now checks the gap is closed: the ticket's
  // fix list loads without an error, and a submitted fix is checked and judged (as F02/F03 do on the full chain).
  test('J13 Submit a fix on the demo backend (fix API present since backend part 2)', async ({ page, log }, info) => {
    await page.goto(`/#/runs/${runId}/tickets`)
    await page.locator('table.table tbody tr a').first().click()
    await expect(page.getByRole('heading', { level: 2, name: 'Submit a fix' })).toBeVisible()
    await page.waitForLoadState('networkidle')
    await expect(page.getByRole('alert')).toHaveCount(0)
    const before = await page.locator('.fix').count()
    await page.getByLabel('Fix code').fill('CREATE OR REPLACE VIEW org_chart AS SELECT 1 AS emp_id;')
    await page.getByRole('button', { name: 'Check this fix' }).click()
    await expect(page.locator('.fix')).toHaveCount(before + 1)
    const fix = page.locator('.fix').first()
    await expect(fix.locator('.badge')).not.toHaveText(/queued|running/, { timeout: 60_000 })
    info.annotations.push({ type: 'verdict', description: (await fix.innerText()).split('\n').slice(0, 3).join(' | ') })
    await shot(page, info, 'J13-submit-fix-demo')
    expect(log.failed.filter((f) => f.includes('/fixes'))).toEqual([])
  })

  test('J14 starting two runs at once (API)', async ({ request }) => {
    const a = await request.post(`/api/v1/projects/${projectId}/runs`)
    const b = await request.post(`/api/v1/projects/${projectId}/runs`)
    test.info().annotations.push({ type: 'statuses', description: `${a.status()} then ${b.status()}: ${await b.text()}` })
    expect(a.status()).toBe(202)
    expect(b.status(), 'a second run while one is queued is refused').toBe(409)
  })
})
