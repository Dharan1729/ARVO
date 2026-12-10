import { test, expect, type Page } from '@playwright/test'
import { apiAs, shot, sql, sql1, uiLogin, watch } from './helpers'

async function open(page: Page, code: string) {
  await page.goto(`/#/alert/${code}`)
  await expect(page.locator('.panel h2')).toBeVisible()
  await expect(page.locator('.panel .chips img').first()).toBeVisible()
}
const imgsLoaded = (page: Page) => page.locator('.panel .chips img').evaluateAll((els) =>
  els.map((e) => ({ src: (e as HTMLImageElement).src.split('/api')[1], ok: (e as HTMLImageElement).complete && (e as HTMLImageElement).naturalWidth > 0 })))

test.describe('Evidence panel', () => {
  test.beforeEach(async ({ page }) => { await uiLogin(page, 'officer') })

  test('all sections present; values match API package; disclaimer shown', async ({ page }) => {
    const w = watch(page)
    const code = sql1(`SELECT alert_code FROM alert WHERE candidate_state='ALERTED' AND change_type='BUILT' ORDER BY severity DESC, alert_code LIMIT 1`)!
    const t0 = Date.now()
    await open(page, code)
    test.info().annotations.push({ type: 'perf', description: `evidence panel open -> first chip visible ${Date.now() - t0} ms` })
    const pkg = await (await (await apiAs('officer')).get(`/alerts/${code}`)).json()
    const panel = page.locator('.panel')
    for (const h of ['Before / after', 'Change metrics', 'Governing geometry & provenance', 'Processing provenance', 'Lifecycle'])
      await expect(panel.getByRole('heading', { name: h })).toBeVisible()
    await expect(panel.locator('.legal-box')).toContainText('not a legal determination')
    await expect(panel.locator('.legal-box')).toContainText('field verification')
    await expect(panel.locator('.metrics')).toContainText(pkg.monitoring_month)
    await expect(panel.locator('.metrics')).toContainText(pkg.confidence.toFixed(2))
    await expect(panel).toContainText(pkg.summary.slice(0, 40))
    await expect(panel.locator('.ts svg')).toBeVisible()
    await expect(panel.locator('.prov').first()).toContainText('Governing')
    const imgs = await imgsLoaded(page)
    expect(imgs.every((i) => i.ok), JSON.stringify(imgs)).toBe(true)
    await panel.screenshot({ path: shot('05-panel-full') })
    // Model provenance: the alert's run list has no model attached (only the CHANGE run)
    const models = pkg.provenance.runs.map((r: { model_name: string | null }) => r.model_name)
    test.info().annotations.push({ type: 'finding', description: `provenance runs: ${pkg.provenance.runs.map((r: { kind: string }) => r.kind).join(',')}; model names: ${JSON.stringify(models)}` })
    expect(w.errors).toEqual([])
  })

  test('ChipCompare: swipe, side-by-side, land-state classes (+legend), SWIR all load', async ({ page }) => {
    const code = sql1(`SELECT al.alert_code FROM alert al WHERE candidate_state='ALERTED' AND change_type='FILL' ORDER BY severity DESC LIMIT 1`)!
    await open(page, code)
    const panel = page.locator('.panel')
    // swipe default
    await expect(panel.locator('.swipe-stage')).toBeVisible()
    const top = panel.locator('.swipe-top')
    await panel.getByLabel('Swipe between before and after').fill('20')
    await expect(top).toHaveAttribute('style', /inset\(0px 80%|inset\(0 80%/)
    await panel.locator('.chips').screenshot({ path: shot('05-chips-swipe-20') })
    await panel.getByRole('button', { name: 'Side by side' }).click()
    await expect(panel.locator('.side figure')).toHaveCount(2)
    await expect(panel.locator('.side figcaption').first()).toContainText('Before')
    await panel.locator('.chips').screenshot({ path: shot('05-chips-side-rgb') })
    for (const [btn, name] of [['Land-state classes', 'landstate'], ['SWIR false colour', 'swir']]) {
      await panel.getByRole('button', { name: btn }).click()
      await page.waitForTimeout(800)
      const imgs = await imgsLoaded(page)
      expect(imgs.length).toBe(2)
      expect(imgs.every((i) => i.ok), `${name}: ${JSON.stringify(imgs)}`).toBe(true)
      if (name === 'landstate') await expect(panel.getByRole('list', { name: 'Land-state classes' })).toBeVisible()
      await panel.locator('.chips').screenshot({ path: shot(`05-chips-side-${name}`) })
    }
  })

  test('ChipCompare: picking another observation date renders a chip on demand from ARD', async ({ page }) => {
    const code = sql1(`SELECT alert_code FROM alert WHERE candidate_state='ALERTED' AND change_type='BUILT' ORDER BY severity DESC LIMIT 1 OFFSET 3`)!
    await open(page, code)
    const sel = page.locator('.panel .chips').getByRole('combobox', { name: /^After/ })
    await expect.poll(() => sel.locator('option').count()).toBeGreaterThan(10)   // dates load asynchronously
    const opts = await sel.locator('option').evaluateAll((o) => o.map((x) => (x as HTMLOptionElement).value))
    const chip = page.waitForResponse((r) => r.url().includes('/chip.png'))
    const t0 = Date.now()
    await sel.selectOption(opts[opts.length - 1])
    const r = await chip
    test.info().annotations.push({ type: 'perf', description: `on-demand chip ${r.status()} in ${Date.now() - t0} ms (${opts.length} dates offered)` })
    expect(r.status()).toBe(200)
    await page.waitForTimeout(500)
    await page.locator('.panel .chips').screenshot({ path: shot('05-chips-on-demand-latest') })
  })

  test('TRANSIENT (reverted) alert is flagged in the panel; ALERTED one is not', async ({ page }) => {
    const tr = sql1(`SELECT alert_code FROM alert WHERE candidate_state='TRANSIENT' AND upper(severity_label)='HIGH' ORDER BY severity DESC LIMIT 1`)!
    await open(page, tr)
    await expect(page.locator('.panel .tag.reverted', { hasText: 'Reverted: change no longer seen' })).toBeVisible()
    await expect(page.locator('.panel .reverted-box')).toContainText('no longer show')
    await page.locator('.panel .panel-head').screenshot({ path: shot('05-transient-flag') })
    // Does the time series / summary explain WHEN it reverted? (last_seen is in the API but not shown)
    const pkg = await (await (await apiAs('officer')).get(`/alerts/${tr}`)).json()
    const shownLastSeen = await page.locator('.panel').textContent()
    test.info().annotations.push({ type: 'finding', description: `transient ${tr}: last_seen ${pkg.persistence.last_seen} shown in panel: ${shownLastSeen?.includes(pkg.persistence.last_seen)}; status still ${pkg.status} (open)` })
    const ok = sql1(`SELECT alert_code FROM alert WHERE candidate_state='ALERTED' ORDER BY alert_code LIMIT 1`)!
    await open(page, ok)
    await expect(page.locator('.panel .tag.warn', { hasText: 'reverted' })).toHaveCount(0)
  })

  test('alert without frozen evidence chips falls back to nearest observation chips', async ({ page }) => {
    const code = sql1(`SELECT a.alert_code FROM alert a WHERE NOT EXISTS (SELECT 1 FROM evidence_item e WHERE e.alert_id=a.alert_id AND e.kind='CHIP_AFTER') ORDER BY 1 LIMIT 1`)!
    const n = sql1(`SELECT count(*) FROM alert a WHERE NOT EXISTS (SELECT 1 FROM evidence_item e WHERE e.alert_id=a.alert_id AND e.kind='CHIP_AFTER')`)
    await page.goto(`/#/alert/${code}`)
    await expect(page.locator('.panel h2')).toBeVisible()
    await page.waitForTimeout(3000)
    const caps = await page.locator('.panel .chips figcaption').textContent()
    test.info().annotations.push({ type: 'finding', description: `${n} alerts have no frozen chips; ${code} shows: ${caps}` })
    await page.locator('.panel .chips').screenshot({ path: shot('05-no-frozen-chips') })
  })

  test('time series window includes first_seen for older alerts (M4 fixed)', async ({ page }) => {
    const code = sql1(`SELECT alert_code FROM alert WHERE first_seen < '2024-06-01' AND candidate_state='ALERTED' ORDER BY severity DESC LIMIT 1`)!
    await open(page, code)
    const pkg = await (await (await apiAs('officer')).get(`/alerts/${code}`)).json()
    const svg = page.locator('.panel .ts svg')
    await expect(svg).toBeVisible()
    const label = svg.locator('text', { hasText: 'first seen' })
    const x = Number(await label.getAttribute('x'))
    const firstMonth = await svg.locator('text.axis').nth(5).textContent()
    await page.locator('.panel .ts').screenshot({ path: shot('05-timeseries-first-seen-onchart') })
    test.info().annotations.push({ type: 'info', description: `${code} first_seen ${pkg.persistence.first_seen}, chart label x=${x}, axis starts ~${firstMonth}` })
    expect(x, 'first-seen marker is inside the plotted area').toBeGreaterThan(0)
  })

  test('before/after season mismatch (monsoon vs dry) across evidence pairs', async () => {
    const r = sql(`WITH p AS (SELECT alert_id, max(obs_date) FILTER (WHERE kind='CHIP_BEFORE') b, max(obs_date) FILTER (WHERE kind='CHIP_AFTER') a FROM evidence_item GROUP BY 1)
                   SELECT count(*) FILTER (WHERE a IS NOT NULL), count(*) FILTER (WHERE (extract(month FROM b) BETWEEN 6 AND 10) <> (extract(month FROM a) BETWEEN 6 AND 10)),
                          round(avg(a-b)), min(a-b), max(a-b) FROM p`)[0]
    test.info().annotations.push({ type: 'finding', description: `pairs ${r[0]}; monsoon/dry mismatch ${r[1]}; before->after gap avg ${r[2]} d (min ${r[3]}, max ${r[4]})` })
    expect(Number(r[1])).toBeGreaterThan(0)
  })

  test('evidence register: every item has sha256 and its URL is served (200, image/png)', async ({ page }) => {
    const code = sql1(`SELECT alert_code FROM alert WHERE candidate_state='ALERTED' ORDER BY alert_code LIMIT 1 OFFSET 7`)!
    await open(page, code)
    await page.locator('.panel details summary').click()
    const links = await page.locator('.panel details a').evaluateAll((as) => as.map((a) => (a as HTMLAnchorElement).getAttribute('href')))
    expect(links.length).toBeGreaterThanOrEqual(6)
    for (const l of links) {
      const r = await page.request.get(l!)
      expect(r.status(), l!).toBe(200)
      expect(r.headers()['content-type']).toContain('image/png')
    }
    await expect(page.locator('.panel details li').first()).toContainText('sha256')
  })

  test('headline area vs area inside governing boundary (zone wording) — FINDING', async ({ page }) => {
    // Top-ranked alert: zone INSIDE_GOVERNING, but most of the polygon lies outside the boundary
    const c = await apiAs('officer')
    const top = (await (await c.get('/alerts?open_only=true&sort=severity&limit=1')).json()).items[0]
    const pkg = await (await c.get(`/alerts/${top.alert_code}`)).json()
    await open(page, top.alert_code)
    await page.locator('.panel .metrics').screenshot({ path: shot('05-zone-area-mismatch-metrics') })
    const share = (pkg.zone_areas_computed.inside_governing_m2 ?? 0) / pkg.area_m2
    test.info().annotations.push({ type: 'finding', description: `#1 alert ${top.alert_code}: zone ${pkg.zone}, area ${pkg.area_m2} m², inside governing ${pkg.zone_areas_computed.inside_governing_m2} m² (${(share * 100).toFixed(0)}%), engine zone_areas ${JSON.stringify(pkg.zone_areas)}; summary: "${pkg.summary}"` })
    const stats = sql(`SELECT count(*) FILTER (WHERE (zone_areas->>'INSIDE_GOVERNING')::float / area_m2 < 0.5), count(*) FROM alert WHERE zone='INSIDE_GOVERNING'`)[0]
    test.info().annotations.push({ type: 'finding', description: `${stats[0]}/${stats[1]} INSIDE_GOVERNING alerts have <50% of their area inside the governing boundary` })
  })
})
