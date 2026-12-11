import path from 'node:path'
import { test, expect, createProject, uploadSamples, shot, unique, cardScrollProblems, FIXTURES, SAMPLE_FILES } from './helpers'
import { DEMO_API_URL } from './env'

const fileRows = (page: import('@playwright/test').Page) => page.locator('table.compact tbody tr')

test.describe('demo: upload validation', () => {
  test('U01 rejects a .txt file and saves nothing', async ({ page }, info) => {
    await createProject(page, unique('Upload txt'))
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'notes.txt'))
    await expect(page.getByRole('alert')).toBeVisible()
    info.annotations.push({ type: 'message', description: await page.getByRole('alert').innerText() })
    await expect(page.getByText('No files uploaded yet.')).toBeVisible()
    await shot(page, info, 'U01-txt-rejected', false)
  })

  test('U02 rejects a corrupt zip', async ({ page }) => {
    await createProject(page, unique('Upload corrupt zip'))
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'corrupt.zip'))
    await expect(page.getByRole('alert')).toContainText(/corrupt|not a ZIP/i)
    await expect(page.getByText('No files uploaded yet.')).toBeVisible()
  })

  test('U03 rejects a zip with ../ paths', async ({ page }) => {
    await createProject(page, unique('Upload traversal'))
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'traversal.zip'))
    await expect(page.getByRole('alert')).toContainText(/unsafe/i)
    await expect(page.getByText('No files uploaded yet.')).toBeVisible()
  })

  test('U04 one bad file in a batch rejects the whole batch', async ({ page }) => {
    await createProject(page, unique('Upload mixed'))
    await page.getByLabel('Choose files').setInputFiles([SAMPLE_FILES[0], path.join(FIXTURES, 'notes.txt')])
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(page.getByText('No files uploaded yet.')).toBeVisible()
  })

  test('U05 empty .sql file', async ({ page }, info) => {
    await createProject(page, unique('Upload empty'))
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'empty.sql'))
    await page.waitForTimeout(1500)
    const alert = await page.getByRole('alert').count() ? await page.getByRole('alert').innerText() : '(no error)'
    info.annotations.push({ type: 'observed', description: `alert: ${alert}; rows: ${await fileRows(page).count()}` })
    await shot(page, info, 'U05-empty-sql', false)
  })

  test('U06 zip of the samples is unpacked into 7 files', async ({ page }) => {
    await createProject(page, unique('Upload zip'))
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'samples.zip'))
    await expect(page.getByRole('status')).toHaveText('Uploaded 7 files.')
    await expect(fileRows(page)).toHaveCount(7)
  })

  test('U07 same file name replaces the file (no duplicate row)', async ({ page }, info) => {
    await createProject(page, unique('Upload duplicate'))
    await uploadSamples(page)
    const row = fileRows(page).filter({ hasText: '04_functions.sql' })
    const before = await row.innerText()
    await page.getByLabel('Choose files').setInputFiles(path.join(FIXTURES, 'dup', '04_functions.sql'))
    await expect(page.getByRole('status')).toHaveText('Uploaded 1 file.')
    await expect(fileRows(page)).toHaveCount(7)
    await expect(row).not.toHaveText(before)
    info.annotations.push({ type: 'row before/after', description: `${before}  =>  ${await row.innerText()}` })
    await shot(page, info, 'U07-duplicate-replaced', false)
  })
})

test.describe('demo: errors, loading and empty states', () => {
  test('E01 unknown project id', async ({ page }, info) => {
    await page.goto('/#/projects/00000000-0000-4000-8000-000000000000')
    await expect(page.getByRole('alert')).toContainText(/not found/i)
    await shot(page, info, 'E01-unknown-project', false)
  })

  test('E02 malformed project id', async ({ page }, info) => {
    await page.goto('/#/projects/not-a-uuid')
    await expect(page.getByRole('alert')).toBeVisible()
    info.annotations.push({ type: 'message shown', description: await page.getByRole('alert').innerText() })
    await shot(page, info, 'E02-malformed-project', false)
  })

  test('E03 unknown run id: error shown, and polling stops (patch 09)', async ({ page }, info) => {
    let calls = 0
    page.on('request', (r) => { if (r.url().includes('/api/v1/runs/0000')) calls++ })
    await page.goto('/#/runs/00000000-0000-4000-8000-000000000000')
    await expect(page.getByRole('alert')).toBeVisible()
    await page.waitForTimeout(1500)
    const afterLoad = calls          // the dev server mounts twice (React StrictMode): 1 or 2 requests here
    await page.waitForTimeout(8000)  // without the fix, a retry comes every 3 s: at least 2 more by now
    info.annotations.push({ type: 'observed', description: `message "${await page.getByRole('alert').innerText()}"; ${afterLoad} request(s) at load, ${calls} after 9.5 s` })
    await shot(page, info, 'E03-unknown-run', false)
    if (process.env.PV_FIXES_APPLIED) {
      expect(afterLoad, 'at most one request per mount').toBeLessThanOrEqual(2)
      expect(calls, 'no request after the error was shown').toBe(afterLoad)
    }
  })

  test('E04 unknown ticket object on a real run', async ({ page, request }) => {
    const runs = await (await request.get('/api/v1/projects')).json()
    let list: { id: string }[] = []
    for (const p of runs.filter((p: { file_count: number }) => p.file_count > 0)) {
      list = await (await request.get(`/api/v1/projects/${p.id}/runs`)).json()
      if (list.length) break
    }
    expect(list.length, 'needs a run from the demo-journey project').toBeGreaterThan(0)
    await page.goto(`/#/runs/${list[0].id}/tickets/no.such.object`)
    await expect(page.getByRole('alert')).toContainText('This run has no ticket for no.such.object')
  })

  test('E05 API unreachable shows a clear message', async ({ page }, info) => {
    await page.route('**/api/v1/projects', (r) => r.abort('connectionrefused'))
    await page.goto('/#/')
    await expect(page.getByRole('alert')).toContainText('The server cannot be reached')
    await shot(page, info, 'E05-api-down', false)
  })

  test('E06 loading state while the list is slow', async ({ page }, info) => {
    await page.route('**/api/v1/projects', async (r) => { await new Promise((res) => setTimeout(res, 2500)); await r.continue() })
    await page.goto('/#/')
    await expect(page.getByText('Loading…')).toBeVisible()
    await shot(page, info, 'E06-loading', false)
  })

  test('E07 empty projects list', async ({ page }) => {
    await page.route('**/api/v1/projects', (r) => r.fulfill({ json: [] }))
    await page.goto('/#/')
    await expect(page.getByText('No projects yet. Create one above.')).toBeVisible()
  })

  test('E08 server error while creating a project is shown', async ({ page }) => {
    await page.goto('/#/')
    await page.route('**/api/v1/projects', (r) => r.request().method() === 'POST'
      ? r.fulfill({ status: 500, contentType: 'text/plain', body: 'boom' }) : r.continue())
    await page.getByLabel('New project').fill('will fail')
    await page.getByRole('button', { name: 'Create project' }).click()
    await expect(page.getByRole('alert')).toContainText('500')
  })

  test('E09 duplicate project names are accepted', async ({ page, request }, info) => {
    const name = unique('Duplicate name')
    await createProject(page, name)
    await createProject(page, name)
    const all = await (await request.get('/api/v1/projects')).json()
    const same = all.filter((p: { name: string }) => p.name === name)
    info.annotations.push({ type: 'observed', description: `${same.length} projects named "${name}"` })
    expect(same.length).toBe(2)
  })

  test('E10 no way to delete a project (UI and API)', async ({ page, request }, info) => {
    await createProject(page, unique('No delete'))
    await expect(page.getByRole('button', { name: /delete|remove/i })).toHaveCount(0)
    await expect(page.getByRole('link', { name: /delete|remove/i })).toHaveCount(0)
    // Read the API description instead of trying DELETE, so nothing can be deleted by this test.
    const spec = await (await request.get(`${DEMO_API_URL}/openapi.json`)).json()
    const deletes = Object.entries(spec.paths).filter(([, ops]) => 'delete' in (ops as object)).map(([p]) => p)
    info.annotations.push({ type: 'DELETE operations in the API', description: deletes.join(', ') || 'none' })
    expect(deletes.filter((p) => p.startsWith('/api/v1/projects'))).toEqual([])
  })

  test('E11 HTML in a project name is shown as text', async ({ page }) => {
    let dialog = false
    page.on('dialog', async (d) => { dialog = true; await d.dismiss() })
    const name = `<img src=x onerror=alert(1)> ${unique('xss')}`
    await createProject(page, name)
    await page.goto('/#/')
    await expect(page.getByRole('link', { name })).toBeVisible()
    expect(dialog).toBe(false)
    expect(await page.locator('main img, .content img').count()).toBe(0)
  })

  test('E12 120-character name layout', async ({ page }, info) => {
    const name = ('Long' + 'x'.repeat(116)).slice(0, 120)
    await createProject(page, name)
    await shot(page, info, 'E12-long-name', false)
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    info.annotations.push({ type: 'horizontal overflow px', description: String(overflow) })
    expect.soft(overflow, 'page should not scroll sideways').toBeLessThanOrEqual(0)
  })
})

test.describe('demo: responsive', () => {
  for (const vp of [{ w: 768, h: 1024, n: 'tablet' }, { w: 390, h: 844, n: 'phone' }]) {
    test(`R ${vp.n} ${vp.w}px: projects, project and run pages`, async ({ page, request }, info) => {
      await page.setViewportSize({ width: vp.w, height: vp.h })
      // Hide the deliberately unbreakable 120-character name from E12, so this measures normal data only.
      await page.route('**/api/v1/projects', async (r) => {
        if (r.request().method() !== 'GET') return r.continue()
        const res = await r.fetch(); const list = await res.json()
        await r.fulfill({ response: res, json: list.filter((p: { name: string }) => !/\S{40,}/.test(p.name)) })
      })
      const projects = await (await request.get('/api/v1/projects')).json()
      let p: { id: string } | undefined, done: { id: string } | undefined
      for (const x of projects.filter((x: { file_count: number }) => x.file_count === 7)) {
        const runs = await (await request.get(`/api/v1/projects/${x.id}/runs`)).json()
        done = runs.find((r: { status: string }) => r.status === 'completed')
        if (done) { p = x; break }
      }
      if (!p || !done) throw new Error('needs a completed run of the 7 samples from the demo-journey project')
      const pages = [['projects', '/#/'], ['project', `/#/projects/${p.id}`], ['run', `/#/runs/${done.id}`], ['tickets', `/#/runs/${done.id}/tickets`]]
      const result: string[] = []
      for (const [label, url] of pages) {
        await page.goto(url)
        await page.waitForLoadState('networkidle')
        await page.waitForTimeout(500)
        await shot(page, info, `R-${vp.n}-${label}`)
        const o = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
        result.push(`${label}: ${o}px`)
        expect.soft(o, `${label} page scrolls sideways at ${vp.w}px`).toBeLessThanOrEqual(0)
      }
      info.annotations.push({ type: 'horizontal overflow', description: result.join(', ') })
    })
  }
})

test.describe('demo: cards do not scroll by accident (global .card overflow rule from patch 09)', () => {
  for (const vp of [{ w: 1366, h: 900, n: 'desktop' }, { w: 390, h: 844, n: 'phone' }]) {
    test(`C ${vp.n}: projects, project, run tabs, ticket`, async ({ page, request }, info) => {
      await page.setViewportSize({ width: vp.w, height: vp.h })
      const projects = await (await request.get('/api/v1/projects')).json()
      let p: { id: string } | undefined, run: { id: string } | undefined
      for (const x of projects.filter((x: { file_count: number }) => x.file_count === 7)) {
        const runs = await (await request.get(`/api/v1/projects/${x.id}/runs`)).json()
        run = runs.find((r: { status: string }) => r.status === 'completed'); if (run) { p = x; break }
      }
      expect(run, 'needs a completed run of the 7 samples from the demo-journey project').toBeTruthy()
      const found: string[] = []
      for (const [label, url] of [['projects', '/#/'], ['project', `/#/projects/${p!.id}`], ['objects', `/#/runs/${run!.id}`],
        ['readiness', `/#/runs/${run!.id}/readiness`], ['tickets', `/#/runs/${run!.id}/tickets`]] as const) {
        await page.goto(url); await page.waitForLoadState('networkidle'); await page.waitForTimeout(300)
        found.push(...(await cardScrollProblems(page)).map((f) => `${label}: ${f}`))
      }
      await page.goto(`/#/runs/${run!.id}/tickets`); await page.locator('table.table tbody tr a').first().click()
      await page.waitForLoadState('networkidle'); await page.waitForTimeout(300)
      found.push(...(await cardScrollProblems(page)).map((f) => `ticket: ${f}`))
      await page.getByLabel('Fix code').focus()
      found.push(...(await cardScrollProblems(page)).map((f) => `ticket (fix box focused): ${f}`))
      info.annotations.push({ type: 'cards checked', description: found.length ? found.join(' | ') : 'none scroll by accident' })
      expect(found).toEqual([])
    })
  }
})
