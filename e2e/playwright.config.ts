import { defineConfig, devices } from '@playwright/test'

// Isolated stack: Vite :5174 -> API :8011 -> Postgres DB llw_e2e (see REPORT.md "How to re-run").
export default defineConfig({
  testDir: './tests',
  timeout: 120_000,
  globalTimeout: 90 * 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,                 // lifecycle/audit specs mutate llw_e2e and are order-dependent
  retries: 0,
  reporter: [['list'], ['json', { outputFile: 'artifacts/results.json' }], ['html', { open: 'never', outputFolder: 'artifacts/html' }]],
  use: {
    baseURL: process.env.LLW_E2E_BASE ?? 'http://localhost:5174',
    viewport: { width: 1600, height: 1000 },
    screenshot: 'off',            // failure screenshots of the WebGL map hung teardown ~15 min
    trace: 'off',
    acceptDownloads: true,
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1600, height: 1000 } } }],
})
