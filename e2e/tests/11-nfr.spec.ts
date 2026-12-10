import { test, expect } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import { apiAs, shot, sql1, uiLogin, watch } from './helpers'

const median = (a: number[]) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)]

test.describe('Non-functional', () => {
  test('API latency (median of 5) for key endpoints', async () => {
    const c = await apiAs('analyst')
    const code = sql1(`SELECT alert_code FROM alert ORDER BY severity DESC LIMIT 1`)!
    const asset = sql1(`SELECT a.asset_code FROM alert al JOIN asset a USING(asset_id) WHERE alert_code='${code}'`)!
    const eps = [`/alerts?open_only=true&limit=200`, `/alerts?open_only=true&format=geojson&limit=1000`, `/alerts/${code}`,
      `/assets/${asset}/timeseries?months=24`, `/assets/${asset}/observations`, `/stats/overview`, `/reports/monthly?month=2026-08`,
      `/audit/verify`, `/ogc/collections/alerts/items?limit=100`]
    const adm = await apiAs('admin')
    const out: string[] = []
    for (const e of eps) {
      const t: number[] = []; let size = 0
      for (let i = 0; i < 5; i++) {
        const t0 = Date.now(); const r = await (e.startsWith('/audit') ? adm : c).get(e); t.push(Date.now() - t0)
        expect(r.status(), e).toBe(200); size = (await r.body()).length
      }
      out.push(`${e}: ${median(t)} ms (${Math.round(size / 1024)} KB)`)
    }
    test.info().annotations.push({ type: 'perf', description: out.join(' | ') })
  })

  test('page load timings and console/network errors on every page', async ({ page }) => {
    const w = watch(page)
    await uiLogin(page, 'admin')
    const code = sql1(`SELECT alert_code FROM alert ORDER BY severity DESC LIMIT 1 OFFSET 5`)!
    const asset = sql1(`SELECT a.asset_code FROM alert al JOIN asset a USING(asset_id) WHERE alert_code='${code}'`)!
    const pages: [string, string][] = [['queue', '.alert-list li'], [`alert/${code}`, '.panel .chips img'], ['dashboard', '.kpi'],
      ['reports', '.kpi'], ['review', 'table.data tbody tr'], ['audit', 'table.data tbody tr'], [`asset/${asset}`, '.ts svg']]
    const out: string[] = []
    for (const [p, sel] of pages) {
      const t0 = Date.now()
      await page.goto(`/#/${p}`); await page.reload()
      await expect(page.locator(sel).first()).toBeVisible({ timeout: 30_000 })
      out.push(`${p.split('/')[0]}: ${Date.now() - t0} ms`)
    }
    test.info().annotations.push({ type: 'perf', description: out.join(' | ') })
    test.info().annotations.push({ type: 'info', description: `console errors: ${w.errors.length}; failed requests: ${w.bad.filter((b) => !b.includes('/api/me')).join(' | ') || 'none'}` })
    expect(w.errors).toEqual([])
  })

  for (const [name, vp] of [['1366x768', { width: 1366, height: 768 }], ['tablet-768x1024', { width: 768, height: 1024 }], ['mobile-390x844', { width: 390, height: 844 }]] as const) {
    test(`responsive layout at ${name}`, async ({ page }) => {
      await page.setViewportSize(vp)
      await uiLogin(page, 'inspector')
      await page.waitForTimeout(1500)
      await page.screenshot({ path: shot(`11-responsive-${name}-queue`) })
      const code = sql1(`SELECT alert_code FROM alert ORDER BY severity DESC LIMIT 1`)!
      await page.goto(`/#/alert/${code}`)
      await expect(page.locator('.panel h2')).toBeVisible()
      await page.waitForTimeout(1500)
      await page.screenshot({ path: shot(`11-responsive-${name}-panel`) })
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      const panel = await page.locator('.panel').boundingBox()
      const queue = await page.locator('.queue').boundingBox()
      test.info().annotations.push({ type: 'finding', description: `${name}: horizontal overflow ${overflow}px; panel ${JSON.stringify(panel)}; queue ${JSON.stringify(queue)}` })
    })
  }

  test('accessibility (axe, WCAG 2.1 A/AA) on main pages', async ({ page }) => {
    const out: string[] = []
    const run = async (label: string) => {
      const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).exclude('.maplibregl-canvas').analyze()
      out.push(`${label}: ${r.violations.length} rules [${r.violations.map((v) => `${v.id}(${v.impact},${v.nodes.length})`).join(', ')}]`)
    }
    await page.goto('/'); await expect(page.getByLabel('Username')).toBeVisible(); await run('login')
    await uiLogin(page, 'admin'); await page.waitForTimeout(1500); await run('queue')
    const code = sql1(`SELECT alert_code FROM alert ORDER BY severity DESC LIMIT 1`)!
    await page.goto(`/#/alert/${code}`); await expect(page.locator('.panel .chips img').first()).toBeVisible(); await run('evidence')
    await page.goto('/#/dashboard'); await expect(page.locator('.kpi').first()).toBeVisible(); await run('dashboard')
    await page.goto('/#/reports'); await expect(page.locator('.kpi').first()).toBeVisible(); await run('reports')
    await page.goto('/#/audit'); await expect(page.locator('table.data tbody tr').first()).toBeVisible(); await run('audit')
    test.info().annotations.push({ type: 'a11y', description: out.join(' || ') })
  })

  test('keyboard: tab to queue item, Enter opens panel; dialog Escape closes; focus visible', async ({ page }) => {
    await uiLogin(page, 'officer')
    await page.waitForTimeout(1000)
    let found = false
    for (let i = 0; i < 40 && !found; i++) {
      await page.keyboard.press('Tab')
      found = await page.evaluate(() => document.activeElement?.classList.contains('alert-item') ?? false)
    }
    expect(found, 'reach an alert row via Tab').toBe(true)
    const outline = await page.evaluate(() => { const s = getComputedStyle(document.activeElement!); return `${s.outlineStyle} ${s.outlineWidth} ${s.boxShadow}` })
    await page.keyboard.press('Enter')
    await expect(page.locator('.panel h2')).toBeVisible()
    await page.locator('.panel .actions button').first().focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog')).toBeVisible()
    const focusInDialog = await page.evaluate(() => !!document.activeElement?.closest('[role=dialog]'))
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toBeHidden()
    test.info().annotations.push({ type: 'finding', description: `focus style on alert row: ${outline}; focus moved into dialog on open: ${focusInDialog}` })
  })

  test('login throttling (default 8 failures / 5 min) — disabled in this run', async () => {
    test.info().annotations.push({ type: 'info', description: 'API started with LLW_LOGIN_MAX_FAILURES=1000 to avoid locking out test users; throttling not exercised' })
  })
})
