import { test as base, expect, type Locator, type Page, type TestInfo } from '@playwright/test'
import path from 'node:path'
import { SAMPLES, sampleFiles } from './env'

export { SAMPLES }
export const SAMPLE_FILES = sampleFiles()
export const FIXTURES = path.join(__dirname, '..', 'fixtures')

export const unique = (label: string) => `QA ${label} ${new Date().toISOString().slice(11, 19)}-${Math.random().toString(36).slice(2, 6)}`

type Log = { console: string[]; failed: string[] }

/** Every test records browser console errors and API responses >= 400, attached to the report. */
export const test = base.extend<{ log: Log }>({
  log: async ({ page }, provide, info: TestInfo) => {
    const log: Log = { console: [], failed: [] }
    page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') log.console.push(`[${m.type()}] ${m.text()}`) })
    page.on('pageerror', (e) => log.console.push(`[pageerror] ${e.message}`))
    page.on('requestfailed', (r) => log.failed.push(`FAILED ${r.method()} ${r.url()} ${r.failure()?.errorText}`))
    page.on('response', (r) => { if (r.url().includes('/api/') && r.status() >= 400) log.failed.push(`${r.status()} ${r.request().method()} ${r.url()}`) })
    await provide(log)   // Playwright's fixture callback, named so the React hooks lint rule does not mistake it for React's use()
    await info.attach('console-and-network.json', { body: JSON.stringify(log, null, 2), contentType: 'application/json' })
  },
})
export { expect }

/**
 * Types a secret (a test password) without it reaching the report. Playwright puts the value of
 * locator.fill() in the step title, so the HTML report would keep every password typed with it.
 * This sets the value through the input's native setter and fires the input event React listens to.
 */
export async function fillSecret(field: Locator, value: string) {
  await field.evaluate((el, secret) => {
    const input = el as HTMLInputElement
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, secret)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  }, value)
}

export async function createProject(page: Page, name: string) {
  await page.goto('/#/')
  await page.getByLabel('New project').fill(name)
  await page.getByRole('button', { name: 'Create project' }).click()
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()
  return decodeURIComponent(page.url().split('#/projects/')[1])
}

export async function uploadSamples(page: Page) {
  await page.getByLabel('Choose files').setInputFiles(SAMPLE_FILES)
  await expect(page.getByRole('status')).toHaveText(`Uploaded ${SAMPLE_FILES.length} files.`)
}

/** Starts a run and waits for it to finish; returns the run id and the statuses the API reported. */
export async function startRunAndWait(page: Page) {
  const seen: string[] = []
  page.on('response', async (r) => {
    if (/\/api\/v1\/runs\/[^/?]+$/.test(r.url()) && r.ok()) {
      try { const s = (await r.json()).status; if (seen.at(-1) !== s) seen.push(s) } catch { /* ignore */ }
    }
  })
  await page.getByRole('button', { name: 'Start migration' }).click()
  await page.waitForURL(/#\/runs\//)
  const runId = decodeURIComponent(page.url().split('#/runs/')[1].split('/')[0])
  await expect(page.getByRole('heading', { level: 1 })).toContainText('completed', { timeout: 60_000 })
  return { runId, seen }
}

/** Every .card on the page: does it scroll? Vertical scrolling is never intended; sideways only for a card
 *  holding a table (patch 09 lets wide tables scroll inside their card). Returns the offenders. */
export async function cardScrollProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => [...document.querySelectorAll<HTMLElement>('.card')].flatMap((c, i) => {
    const name = (c.querySelector('h1,h2,label')?.textContent ?? c.textContent ?? '').trim().slice(0, 40)
    const out: string[] = []
    if (c.scrollHeight - c.clientHeight > 1) out.push(`card ${i} "${name}" scrolls vertically (${c.scrollHeight - c.clientHeight}px)`)
    if (c.scrollWidth - c.clientWidth > 1 && !c.querySelector('table')) out.push(`card ${i} "${name}" scrolls sideways without a table`)
    return out
  }))
}

export async function shot(page: Page, info: TestInfo, name: string, fullPage = true) {
  const file = info.outputPath(`${name}.png`)
  await page.screenshot({ path: file, fullPage })
  await info.attach(name, { path: file, contentType: 'image/png' })
}
