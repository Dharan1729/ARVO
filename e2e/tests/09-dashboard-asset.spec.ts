import { test, expect } from '@playwright/test'
import { apiAs, shot, sql, sql1, uiLogin, watch } from './helpers'

const RESOLVED = `('DISMISSED','MERGED','CLOSED','NO_ENCROACHMENT','AUTHORISED_WORK')`

test.describe('Overview dashboard', () => {
  test('KPIs match DB truth (senior, statewide)', async ({ page }) => {
    const w = watch(page)
    await uiLogin(page, 'senior')
    await page.getByRole('link', { name: 'Overview' }).click()
    await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible()
    // reverted (TRANSIENT) alerts are not counted as open cases (B3 fix); they are reported as open_reverted
    const LIVE = `candidate_state IS DISTINCT FROM 'TRANSIENT'`
    const open = sql1(`SELECT count(*) FROM alert WHERE status::text NOT IN ${RESOLVED} AND ${LIVE}`)!
    const openHigh = sql1(`SELECT count(*) FROM alert WHERE status::text NOT IN ${RESOLVED} AND ${LIVE} AND upper(severity_label)='HIGH'`)!
    const total = sql1(`SELECT count(*) FROM alert`)!
    const kpi = (l: string) => page.locator('.kpi').filter({ has: page.locator('.kpi-label', { hasText: new RegExp(`^${l}`) }) })
    await expect(kpi('Open alerts').locator('.kpi-value')).toHaveText(open)
    await expect(kpi('Open alerts').locator('.kpi-sub')).toContainText(`${total} total`)
    await expect(kpi('Open — high severity').locator('.kpi-value')).toHaveText(openHigh)
    const monitored = sql1(`SELECT count(*) FROM asset WHERE valid_to IS NULL AND monitoring_state='MONITORED'`)!
    await expect(kpi('Monitored assets').locator('.kpi-value')).toHaveText(monitored)
    const overdue = sql1(`SELECT count(*) FROM alert WHERE status::text NOT IN ${RESOLVED} AND due_at < now()`)!
    await expect(kpi('Overdue').locator('.kpi-value')).toHaveText(overdue)
    await page.screenshot({ path: shot('09-dashboard-senior'), fullPage: true })
    // ageing is computed from created_at (pipeline load date), so all open alerts sit in 0-30 days
    const ov = await (await (await apiAs('senior')).get('/stats/overview')).json()
    test.info().annotations.push({ type: 'finding', description: `ageing buckets ${JSON.stringify(ov.alerts.ageing_open)}; coverage ${JSON.stringify(ov.coverage.last_month)}` })
    // district scorecard matches DB
    for (const d of ov.alerts.by_district) {
      expect(d.total).toBe(Number(sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name='${d.district}'`)))
    }
    expect(w.errors).toEqual([])
  })

  test('KPI click-through and scorecard row drill into the queue with filters', async ({ page }) => {
    await uiLogin(page, 'senior')
    await page.goto('/#/dashboard')
    await page.locator('.kpi').filter({ has: page.locator('.kpi-label', { hasText: /^Open — high/ }) }).click()
    await expect(page).toHaveURL(/#\/queue/)
    await expect(page.locator('.filterbar').getByLabel('Severity')).toHaveValue('HIGH')
    await page.goto('/#/dashboard')
    await page.locator('table.data tbody tr', { hasText: 'Siddipet' }).click()
    await expect(page.locator('.filterbar').getByLabel('District')).toHaveValue('Siddipet')
  })

  test('PRD FR-D7 outcome rates / area protected — partially present', async ({ page }) => {
    await uiLogin(page, 'senior')
    await page.goto('/#/dashboard')
    const headings = await page.locator('.dashboard h3').allTextContents()
    test.info().annotations.push({ type: 'finding', description: `dashboard sections: ${headings.join(' | ')}` })
  })
})

test.describe('Asset page', () => {
  test('asset with many alerts: boundaries, provenance, time series, alert history match DB', async ({ page }) => {
    const w = watch(page)
    const code = sql1(`SELECT a.asset_code FROM alert al JOIN asset a USING(asset_id) WHERE a.primary_name IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC LIMIT 1`)!
    await uiLogin(page, 'analyst')
    const t0 = Date.now()
    await page.goto(`/#/asset/${code}`)
    await expect(page.locator('.asset-head h1')).toBeVisible()
    await expect(page.locator('.ts svg')).toBeVisible()
    test.info().annotations.push({ type: 'perf', description: `asset page ${Date.now() - t0} ms` })
    const nAlerts = Number(sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE a.asset_code='${code}'`))
    await expect(page.locator('section', { hasText: 'Alert history' }).locator('tbody tr')).toHaveCount(nAlerts)
    const nB = Number(sql1(`SELECT count(*) FROM asset_boundary b JOIN asset a USING(asset_id) WHERE a.asset_code='${code}' AND b.valid_to IS NULL`))
    await expect(page.getByRole('heading', { name: `Boundaries (${nB})` })).toBeVisible()
    await expect(page.locator('.prov-card.gov')).toHaveCount(1)
    await expect(page.locator('.ref-status')).toContainText('not verified')
    await expect(page.locator('.ts')).toContainText('No usable optical observation')
    // severity dot colour in alert history: labels stored as "High" while colours keyed "HIGH" (FINDING)
    const dotBg = await page.locator('section', { hasText: 'Alert history' }).locator('.sev-label .dot').first().evaluate((e) => getComputedStyle(e).backgroundColor)
    test.info().annotations.push({ type: 'finding', description: `${code}: ${nAlerts} alerts on one asset; history severity dot background = ${dotBg}` })
    await page.screenshot({ path: shot('09-asset-page'), fullPage: true })
    await page.locator('section', { hasText: 'Alert history' }).locator('tbody tr').first().click()
    await expect(page).toHaveURL(/#\/alert\//)
    expect(w.errors).toEqual([])
  })

  test('superseded boundary toggle; back button; unknown asset', async ({ page }) => {
    const code = sql1(`SELECT asset_code FROM asset a WHERE EXISTS (SELECT 1 FROM asset_boundary b WHERE b.asset_id=a.asset_id AND b.valid_to IS NOT NULL) LIMIT 1`)
    await uiLogin(page, 'analyst')
    if (code) {
      await page.goto(`/#/asset/${code}`)
      await page.getByLabel('include superseded versions').check()
      await expect(page.locator('.tag', { hasText: 'superseded' }).first()).toBeVisible()
    } else test.info().annotations.push({ type: 'info', description: 'no superseded boundaries in DB' })
    await page.goto('/#/asset/TG-NOPE-9999')
    await expect(page.locator('.error')).toContainText('not found')
  })

  test('month status (OBSERVED/PARTIAL/NONE) for each month in timeseries API is consistent', async () => {
    const code = sql1(`SELECT asset_code FROM asset WHERE monitoring_state='MONITORED' ORDER BY asset_code LIMIT 1`)!
    const ts = await (await (await apiAs('analyst')).get(`/assets/${code}/timeseries?months=24`)).json()
    const statuses = new Set(ts.months.map((m: { status: string }) => m.status))
    test.info().annotations.push({ type: 'info', description: `${code} month statuses: ${[...statuses].join(',')}; no-usable months ${ts.no_usable_observation_months.length}/24; last month ${ts.months.at(-1).month}=${ts.months.at(-1).status}` })
    expect(ts.months.length).toBe(24)
  })
})
