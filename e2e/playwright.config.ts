import { defineConfig } from '@playwright/test'
import { DEMO_URL, FULL_URL } from './tests/env'

// Browser QA against two running environments (nothing here starts or stops them; see README.md):
//   demo : frontend with the dev no-login switch -> backend with logins off, recorded answers
//   full : normal frontend -> backend with AUTH_ENABLED=true and three test users
// demo-edge depends on demo-journey: its run, ticket and layout tests need the completed run the
// journey creates, so a fresh database runs them in the right order instead of skipping them.
export default defineConfig({
  testDir: './tests',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list'], ['json', { outputFile: 'results/results.json' }], ['html', { outputFolder: 'results/html', open: 'never' }]],
  outputDir: 'results/artifacts',
  use: {
    screenshot: 'on',
    trace: 'retain-on-failure',
    viewport: { width: 1366, height: 900 },
    acceptDownloads: true,
  },
  projects: [
    { name: 'demo-journey', testMatch: /demo\.journey\.spec\.ts/, use: { baseURL: DEMO_URL } },
    { name: 'demo-edge', testMatch: /demo\.edge\.spec\.ts/, dependencies: ['demo-journey'], use: { baseURL: DEMO_URL } },
    { name: 'full', testMatch: /full\..*spec\.ts/, use: { baseURL: FULL_URL } },
  ],
})
