import { test, expect, request as pwRequest } from '@playwright/test'
import crypto from 'node:crypto'
import { API, PASSWORD, USERS, apiAs, shot, sql1, token, uiLogin, watch } from './helpers'

// Expected navigation per role (App.tsx): everyone gets queue/overview/report; review = ADMIN|GIS_ANALYST; audit = AUDITOR|ADMIN
const NAV: Record<string, string[]> = {
  admin: ['Alert queue & map', 'Overview', 'Monthly report', 'Registry review', 'Audit trail'],
  analyst: ['Alert queue & map', 'Overview', 'Monthly report', 'Registry review'],
  officer: ['Alert queue & map', 'Overview', 'Monthly report'],
  officer2: ['Alert queue & map', 'Overview', 'Monthly report'],
  inspector: ['Alert queue & map', 'Overview', 'Monthly report'],
  reviewer: ['Alert queue & map', 'Overview', 'Monthly report'],
  senior: ['Alert queue & map', 'Overview', 'Monthly report'],
  auditor: ['Alert queue & map', 'Overview', 'Monthly report', 'Audit trail'],
}
const BULK = new Set(['admin', 'analyst', 'officer', 'officer2'])

test.describe('Auth & role navigation', () => {
  for (const u of USERS) {
    test(`login/logout + nav for ${u}`, async ({ page }) => {
      const w = watch(page)
      await uiLogin(page, u)
      const nav = page.getByRole('navigation', { name: 'Main' }).getByRole('link')
      await expect(nav).toHaveText(NAV[u])
      await expect(page.locator('.userbox')).toContainText(u === 'officer2' ? 'Hyderabad' : u === 'admin' || u === 'senior' || u === 'auditor' ? 'statewide' : 'Rangareddy')
      await expect(page.getByRole('checkbox', { name: 'Select all' })).toHaveCount(BULK.has(u) ? 1 : 0)
      await expect(page.locator('.disclaimer-strip')).toContainText('not a legal determination')
      await page.screenshot({ path: shot(`01-home-${u}`) })
      await page.getByRole('button', { name: 'Sign out' }).click()
      await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
      await page.reload()
      await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()   // cookie cleared, session gone
      expect(w.errors.filter((e) => !/401|Unauthorized/i.test(e)), 'console errors').toEqual([])
    })
  }

  test('wrong password shows error and is not logged in', async ({ page }) => {
    await page.goto('/')
    await page.getByLabel('Username').fill('officer')
    await page.getByLabel('Password').fill('wrong-password')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toContainText('invalid username or password')
    await page.screenshot({ path: shot('01-login-wrong-password') })
    await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)
  })

  test('unknown user gets the same generic error (no user enumeration)', async ({ request }) => {
    const a = await request.post(`${API}/auth/login`, { data: { username: 'nosuchuser', password: 'x' } })
    const b = await request.post(`${API}/auth/login`, { data: { username: 'officer', password: 'x' } })
    expect(a.status()).toBe(401); expect(b.status()).toBe(401)
    expect((await a.json()).detail).toBe((await b.json()).detail)
  })

  test('username is case-insensitive at login', async ({ request }) => {
    const r = await request.post(`${API}/auth/login`, { data: { username: 'OFFICER', password: PASSWORD } })
    expect(r.status()).toBe(200)
    expect((await r.json()).user.username).toBe('officer')
  })

  test('session persists across reload; hash route kept', async ({ page }) => {
    await uiLogin(page, 'officer')
    await page.goto('/#/dashboard')
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  })

  test('new tab in same browser: session bootstraps from the cookie and writes work (M7 fixed)', async ({ context, page }) => {
    await uiLogin(page, 'analyst')
    const code = sql1(`SELECT alert_code FROM alert WHERE status='NEW' ORDER BY alert_code LIMIT 1`)!
    const p2 = await context.newPage()                     // sessionStorage (bearer token) is per-tab
    await p2.goto(`/#/alert/${code}`)
    // /me succeeds via the HttpOnly cookie, so the user appears logged in…
    await expect(p2.getByRole('button', { name: 'Sign out' })).toBeVisible()
    await expect(p2.locator('.panel h2')).toBeVisible()
    // …and GET /auth/session gave this tab its own bearer token, so a POST works (cookie alone never authorises writes).
    await p2.getByRole('button', { name: 'Record review' }).click()
    await p2.getByRole('button', { name: 'Save review' }).click()
    await expect(p2.getByText('Review recorded')).toBeVisible()
    const loggedOut = await p2.getByRole('button', { name: 'Sign in' }).isVisible()
    await p2.screenshot({ path: shot('01-new-tab-write-works') })
    expect(loggedOut).toBe(false)
  })

  test('missing / malformed / tampered / expired token -> 401', async () => {
    const ctx = await pwRequest.newContext({ baseURL: API })
    expect((await ctx.get('/alerts')).status()).toBe(401)
    expect((await ctx.get('/alerts', { headers: { Authorization: 'Bearer garbage' } })).status()).toBe(401)
    const good = await token('officer')
    const [h, p] = good.split('.')
    const claims = JSON.parse(Buffer.from(p, 'base64url').toString())
    const forged = Buffer.from(JSON.stringify({ ...claims, sub: 'admin' })).toString('base64url')
    expect((await ctx.get('/me', { headers: { Authorization: `Bearer ${h}.${forged}.${good.split('.')[2]}` } })).status()).toBe(401)
    // Expired token signed with the e2e API's secret (LLW_E2E_JWT_SECRET): proves expiry is enforced.
    const sign = (c: object) => {
      const hb = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url')
      const pb = Buffer.from(JSON.stringify(c)).toString('base64url')
      return `${hb}.${pb}.${crypto.createHmac('sha256', process.env.LLW_E2E_JWT_SECRET ?? 'llw-e2e-only-secret-not-for-production-0001').update(`${hb}.${pb}`).digest('base64url')}`
    }
    const now = Math.floor(Date.now() / 1000)
    const expired = sign({ sub: 'officer', roles: [], iat: now - 7200, exp: now - 3600, iss: 'llw-api' })
    const r = await ctx.get('/me', { headers: { Authorization: `Bearer ${expired}` } })
    expect(r.status()).toBe(401)
    expect((await r.json()).detail).toContain('expired')
    const alg = Buffer.from(JSON.stringify({ alg: 'none' })).toString('base64url')
    expect((await ctx.get('/me', { headers: { Authorization: `Bearer ${alg}.${p}.` } })).status()).toBe(401)
    await ctx.dispose()
  })

  test('expired session in the UI returns user to login', async ({ page, context }) => {
    await uiLogin(page, 'officer')
    await context.clearCookies()
    await page.evaluate(() => sessionStorage.setItem('llw.token', 'expired.or.invalid'))
    await page.reload()
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  })

  test('logout revokes the token server-side (security fix)', async () => {
    const ctx = await pwRequest.newContext({ baseURL: API })
    const r = await ctx.post('/auth/login', { data: { username: 'reviewer', password: PASSWORD } })
    const t = (await r.json()).access_token
    await ctx.post('/auth/logout', { headers: { Authorization: `Bearer ${t}` } })
    const after = await ctx.get('/me', { headers: { Authorization: `Bearer ${t}` } })
    test.info().annotations.push({ type: 'info', description: `token after logout -> ${after.status()}` })
    expect(after.status()).toBe(401)
    await ctx.dispose()
  })

  test('forbidden actions via API return 403', async () => {
    const code = sql1(`SELECT alert_code FROM alert WHERE status='NEW' ORDER BY alert_code LIMIT 1`)!
    const cases: [string, string, string, unknown, number][] = [
      ['auditor', 'POST', `/alerts/${code}/transition`, { to_status: 'TRIAGED' }, 403],
      ['senior', 'POST', `/alerts/${code}/transition`, { to_status: 'TRIAGED' }, 403],
      ['inspector', 'POST', `/alerts/${code}/transition`, { to_status: 'TRIAGED' }, 403],
      ['reviewer', 'POST', `/alerts/${code}/transition`, { to_status: 'TRIAGED' }, 403],
      ['senior', 'POST', `/alerts/${code}/review`, { stage: 'DESK' }, 403],
      ['auditor', 'POST', `/alerts/${code}/review`, { stage: 'DESK' }, 403],
      ['inspector', 'POST', `/alerts/${code}/review`, { stage: 'DESK' }, 403],
      ['officer', 'GET', '/audit', null, 403],
      ['senior', 'GET', '/audit/verify', null, 403],
      ['officer', 'POST', '/assets/TG-C01-0001/source-links/1/decision', { decision: 'ACCEPTED' }, 403],
      ['reviewer', 'POST', '/assets/TG-C01-0001/source-links/1/decision', { decision: 'ACCEPTED' }, 403],
    ]
    const results: string[] = []
    for (const [u, m, path, body, exp] of cases) {
      const c = await apiAs(u)
      const r = m === 'GET' ? await c.get(path) : await c.post(path, { data: body })
      results.push(`${u} ${m} ${path} -> ${r.status()}`)
      expect(r.status(), `${u} ${m} ${path}`).toBe(exp)
    }
    // inspection with multipart as reviewer/senior
    for (const u of ['reviewer', 'senior', 'auditor']) {
      const c = await apiAs(u)
      const r = await c.post(`/alerts/${code}/inspection`, { multipart: { lon: '78.4', lat: '17.4' } })
      expect(r.status(), `${u} inspection`).toBe(403)
    }
  })

  test('forbidden pages in the UI: officer cannot open audit; registry review route gated too', async ({ page }) => {
    await uiLogin(page, 'officer')
    await page.goto('/#/audit')
    await expect(page.getByText('Not permitted.')).toBeVisible()
    await page.goto('/#/review')
    // Route is gated like the nav (minor 8 fixed)
    await expect(page.getByText('Not permitted.')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Registry match review' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Accept' })).toHaveCount(0)
    await page.screenshot({ path: shot('01-officer-review-route') })
  })

  test('senior & auditor see no lifecycle actions in evidence panel', async ({ page }) => {
    const code = sql1(`SELECT alert_code FROM alert WHERE status='NEW' ORDER BY alert_code LIMIT 1`)!
    for (const u of ['senior', 'auditor']) {
      await uiLogin(page, u)
      await page.goto(`/#/alert/${code}`)
      await expect(page.locator('.panel h2')).toBeVisible()
      const actions = page.locator('.panel .actions button')
      await expect(actions).toHaveText(['Download dossier PDF'])
      await page.screenshot({ path: shot(`01-panel-readonly-${u}`) })
      await page.getByRole('button', { name: 'Sign out' }).click()
      await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
    }
  })

  test('/users: desk roles only, assignable users in scope (security fix)', async () => {
    expect((await (await apiAs('inspector')).get('/users')).status()).toBe(403)
    expect((await (await apiAs('auditor')).get('/users')).status()).toBe(403)
    const r = await (await apiAs('officer')).get('/users')
    expect(r.status()).toBe(200)
    const users = (await r.json()) as { username: string; roles: string[] }[]
    expect(users.every((u) => u.roles.some((x) => ['FIELD_INSPECTOR', 'MONITORING_OFFICER'].includes(x)))).toBe(true)
    expect(users.map((u) => u.username)).not.toContain('admin')
  })

  test('login and failed login are both audited (security fix)', async ({ request }) => {
    const before = Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='app_user' AND entity_id='inspector'`))
    await request.post(`${API}/auth/login`, { data: { username: 'inspector', password: PASSWORD } })
    await request.post(`${API}/auth/login`, { data: { username: 'inspector', password: 'bad' } })
    const after = Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='app_user' AND entity_id='inspector'`))
    test.info().annotations.push({ type: 'info', description: `audit events added for 1 ok + 1 failed login: ${after - before}` })
    expect(after - before).toBeGreaterThanOrEqual(2)
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE action='LOGIN_FAILED' AND entity_id='inspector'`))).toBeGreaterThanOrEqual(1)
  })
})
