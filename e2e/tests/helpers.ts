import { expect, type APIRequestContext, type Page, request as pwRequest } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import path from 'node:path'

export const PASSWORD = 'LLW-demo-2026'
export const API = process.env.LLW_E2E_API ?? 'http://localhost:8011'
export const USERS = ['admin', 'analyst', 'officer', 'officer2', 'inspector', 'reviewer', 'senior', 'auditor'] as const
export type Username = typeof USERS[number]
/** Repo root and project venv python (override with LLW_PYTHON). */
export const ROOT = path.resolve(__dirname, '..', '..')
export const PY = process.env.LLW_PYTHON ?? path.join(ROOT, '.venv', 'bin', 'python')
export const SHOTS = path.join(__dirname, '..', 'screenshots')
export const shot = (name: string) => path.join(SHOTS, `${name}.png`)

/** Run SQL on the isolated llw_e2e DB and return rows as arrays of strings (psql -At). */
export function sql(q: string): string[][] {
  // Direct psycopg connection to localhost:5433/llw_e2e (docker exec hung intermittently and blocked the worker)
  const out = execFileSync(PY, ['-I', path.join(__dirname, '..', 'sqlq.py'), q],
    { encoding: 'utf8', timeout: 45_000, killSignal: 'SIGKILL', stdio: ['ignore', 'pipe', 'pipe'] })
  return out.replace(/\n$/, '').split('\n').filter((l) => l.length).map((l) => l.split('\t'))
}
export const sql1 = (q: string) => sql(q)[0]?.[0]

const tokenCache: Record<string, string> = {}
export async function token(user: string): Promise<string> {
  if (tokenCache[user]) return tokenCache[user]
  const ctx = await pwRequest.newContext()
  const r = await ctx.post(`${API}/auth/login`, { data: { username: user, password: PASSWORD } })
  expect(r.status(), `login ${user}`).toBe(200)
  tokenCache[user] = (await r.json()).access_token
  await ctx.dispose()
  return tokenCache[user]
}
/** API client bound to a user's bearer token (talks to the API directly, not via Vite). */
export async function apiAs(user: string): Promise<APIRequestContext> {
  return pwRequest.newContext({ baseURL: API, extraHTTPHeaders: { Authorization: `Bearer ${await token(user)}` } })
}

/** Collects console errors, page errors and failed (>=400) network responses for a page. */
export function watch(page: Page) {
  const errors: string[] = []
  const bad: string[] = []
  // GET /api/me -> 401 on the signed-out login screen is expected (StrictMode fires it twice); ignore that noise.
  page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('401 (Unauthorized)')) errors.push(m.text()) })
  page.on('pageerror', (e) => errors.push('pageerror: ' + e.message))
  page.on('response', (r) => { if (r.status() >= 400) bad.push(`${r.status()} ${r.request().method()} ${r.url()}`) })
  return { errors, bad }
}

/** Log in through the real login form. */
export async function uiLogin(page: Page, user: string, password = PASSWORD) {
  await page.goto('/')
  await page.getByLabel('Username').fill(user)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
}

/** Reset the persisted queue filters so each test starts from defaults. */
export async function resetFilters(page: Page) {
  await page.evaluate(() => sessionStorage.removeItem('llw.filters'))
}

export async function queueTotal(page: Page): Promise<number> {
  const h = page.locator('.queue-head h2 .muted')
  await expect(h).toHaveText(/\d+/)
  return Number(await h.textContent())
}

/** Pick NEW alerts in llw_e2e that nobody has touched yet (keeps the mutating specs re-runnable). */
export function freshAlerts(n: number, where = 'true'): string[] {
  return sql(`SELECT al.alert_code FROM alert al JOIN asset a USING(asset_id)
              WHERE al.status='NEW' AND NOT EXISTS (SELECT 1 FROM alert_transition t WHERE t.alert_id=al.alert_id)
              AND NOT EXISTS (SELECT 1 FROM review r WHERE r.alert_id=al.alert_id) AND ${where}
              ORDER BY al.alert_code DESC LIMIT ${n}`).map((r) => r[0])
}

/** A filter-bar control (scoped so "Severity" doesn't also match the Sort select's options). */
export const fb = (page: Page, label: string) => page.locator('.filterbar').getByLabel(label)

/** Change a queue filter/sort and wait for the queue JSON response that it triggers. */
export async function setQueue(page: Page, label: string, value: string) {
  const loc = label === 'Sort' ? page.getByLabel('Sort') : fb(page, label)
  if ((await loc.inputValue()) === value) return
  const resp = page.waitForResponse((r) => r.url().includes('/api/alerts?') && !r.url().includes('format=geojson'))
  await loc.selectOption(value)
  await resp
  await page.waitForTimeout(150)
}
