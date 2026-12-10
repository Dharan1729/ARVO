import { test, expect } from '@playwright/test'
import { apiAs, fb, queueTotal, resetFilters, setQueue, shot, sql, sql1, uiLogin, watch } from './helpers'

const count = (where: string) => Number(sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE ${where}`))

test.describe('Alert queue', () => {
  test.beforeEach(async ({ page }) => {
    await uiLogin(page, 'analyst')
    await resetFilters(page)
    await page.reload()
    await queueTotal(page)
    await expect(fb(page, 'District').locator('option')).not.toHaveCount(1)
  })

  test('totals match DB for full-scope user (open + all statuses)', async ({ page }) => {
    const t0 = Date.now()
    const n = await queueTotal(page)
    test.info().annotations.push({ type: 'perf', description: `queue first render ${Date.now() - t0} ms` })
    const open = count(`al.status::text NOT IN ('DISMISSED','MERGED','CLOSED','NO_ENCROACHMENT','AUTHORISED_WORK')`)
    expect(n).toBe(open)
    await setQueue(page, 'Status', '')
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count('true')))
  })

  test('every row is reachable: "Load more" pages through the total (M2 fixed)', async ({ page }) => {
    await setQueue(page, 'Status', '')
    await expect(page.locator('.alert-list > li')).toHaveCount(100)
    await expect(page.getByText(new RegExp(`Showing 100 of ${count('true')}`))).toBeVisible()
    await page.getByRole('button', { name: /Load 100 more/ }).click()
    await expect(page.locator('.alert-list > li')).toHaveCount(200)
    const codes = (await page.locator('.alert-list .ai-sub.muted').allTextContents()).map((t) => t.split(' · ')[0])
    expect(new Set(codes).size).toBe(200)
    await page.locator('.alert-list > li').last().scrollIntoViewIfNeeded()
    await page.screenshot({ path: shot('03-queue-load-more') })
  })

  test('sorting: severity, newest, oldest, area, confidence match API order', async ({ page }) => {
    const c = await apiAs('analyst')
    for (const s of ['severity', 'newest', 'oldest', 'area', 'confidence']) {
      await setQueue(page, 'Sort', s)
      const api = (await (await c.get(`/alerts?open_only=true&sort=${s}&limit=10`)).json()).items.map((i: { alert_code: string }) => i.alert_code)
      await expect(page.locator('.alert-list .ai-sub.muted').first()).toContainText(api[0])
      const ui = (await page.locator('.alert-list .ai-sub.muted').allTextContents()).slice(0, 10).map((t) => t.split(' · ')[0])
      expect(ui, `sort ${s}`).toEqual(api)
    }
    // area sort: verify monotonic in DB terms
    const areas = sql(`SELECT area_m2 FROM alert ORDER BY area_m2 DESC NULLS LAST, alert_code LIMIT 5`).map((r) => Number(r[0]))
    expect(areas).toEqual([...areas].sort((a, b) => b - a))
    // severity sort: all HIGH first
    await setQueue(page, 'Sort', 'severity')
    const firstChips = await page.locator('.alert-list .sev-chip').evaluateAll((els) => els.slice(0, 50).map((e) => e.textContent?.[0]))
    expect(new Set(firstChips)).toEqual(new Set(['H']))
    // "Newest" / ageing are based on created_at (pipeline load time), not detection date: every alert is "1 d" old
    const ages = new Set(sql(`SELECT DISTINCT (now()::date - created_at::date) FROM alert`).map((r) => r[0]))
    test.info().annotations.push({ type: 'finding', description: `distinct age_days across 1251 alerts: ${[...ages].join(',')}` })
  })

  test('district + mandal filters match DB', async ({ page }) => {
    await setQueue(page, 'Status', '')
    const dists = sql(`SELECT DISTINCT district_name FROM asset a WHERE EXISTS (SELECT 1 FROM alert al WHERE al.asset_id=a.asset_id) ORDER BY 1`).map((r) => r[0])
    for (const d of dists) {
      await setQueue(page, 'District', d)
      await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`a.district_name='${d}'`)))
    }
    await setQueue(page, 'District', 'Rangareddy')
    const mandals = await fb(page, 'Mandal').locator('option').allTextContents()
    expect(mandals.length).toBeGreaterThan(1)
    const m = mandals[1]
    await setQueue(page, 'Mandal', m)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`a.district_name='Rangareddy' AND a.mandal_name='${m}'`)))
    await page.screenshot({ path: shot('03-queue-district-mandal') })
  })

  test('severity filter matches DB; status filter empty state', async ({ page }) => {
    await setQueue(page, 'Status', '')
    for (const s of ['HIGH', 'MEDIUM', 'LOW']) {
      await setQueue(page, 'Severity', s)
      await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`upper(al.severity_label)='${s}'`)))
    }
    await setQueue(page, 'Severity', '')
    await setQueue(page, 'Status', 'NEW')
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`al.status='NEW'`)))
    await setQueue(page, 'Status', 'REFERRED')
    const n = count(`al.status='REFERRED'`)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(n))
    if (n === 0) await expect(page.getByText('No alerts match these filters.')).toBeVisible()
    await page.screenshot({ path: shot('03-queue-empty-state') })
  })

  test('month filter: dropdown offers exactly the months that hold alerts (M3 fixed)', async ({ page }) => {
    const opts = (await fb(page, 'Month').locator('option').allTextContents()).filter((o) => o !== 'All')
    const dbMonths = sql(`SELECT DISTINCT to_char(monitoring_month,'YYYY-MM') FROM alert ORDER BY 1`).map((r) => r[0])
    const missing = dbMonths.filter((m) => !opts.includes(m))
    const unreachable = count(`to_char(al.monitoring_month,'YYYY-MM') IN (${missing.map((m) => `'${m}'`).join(',') || "''"})`)
    test.info().annotations.push({ type: 'info', description: `month options ${opts.at(-1)}..${opts[0]}; ${missing.length}/${dbMonths.length} alert months not selectable (${unreachable} alerts)` })
    expect(missing).toEqual([])
    expect([...opts].sort()).toEqual(dbMonths)
    await setQueue(page, 'Status', '')
    const m = opts.find((o) => dbMonths.includes(o))!
    await setQueue(page, 'Month', m)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`to_char(al.monitoring_month,'YYYY-MM')='${m}'`)))
    expect(opts).not.toContain('2026-11')    // no alerts in that month, so it is not offered
  })

  test('search: alert code, asset code and lake name; asset suggestions', async ({ page }) => {
    await setQueue(page, 'Status', '')
    const code = sql1(`SELECT alert_code FROM alert ORDER BY alert_code LIMIT 1`)!
    await fb(page, 'Search').fill(code)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText('1')
    const name = sql1(`SELECT a.primary_name FROM asset a JOIN alert al USING(asset_id) WHERE a.primary_name IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC LIMIT 1`)!
    await fb(page, 'Search').fill(name)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`a.primary_name ILIKE '%${name.replace(/'/g, "''")}%' OR a.name_te ILIKE '%${name.replace(/'/g, "''")}%'`)))
    await expect(page.getByRole('listbox', { name: 'Matching assets' })).toBeVisible()
    await page.screenshot({ path: shot('03-queue-search-suggestions') })
    // HMDA Lake ID / survey no. are promised in the placeholder; check whether identifier search works
    const ident = sql(`SELECT i.scheme, i.value, a.asset_code FROM asset_identifier i JOIN asset a USING(asset_id) WHERE i.scheme NOT IN ('LLW') AND EXISTS (SELECT 1 FROM alert al WHERE al.asset_id=a.asset_id) LIMIT 1`)[0]
    if (ident) {
      await fb(page, 'Search').fill(ident[1])
      await page.waitForTimeout(1200)
      const t = await queueTotal(page)
      test.info().annotations.push({ type: 'finding', description: `search by identifier ${ident[0]}=${ident[1]} (asset ${ident[2]}) -> ${t} alerts in queue` })
    }
    await page.getByRole('button', { name: 'Reset', exact: true }).click()
    await expect(fb(page, 'Search')).toHaveValue('')
  })

  test('change-type and reverted filters exist; zone and cell are API-only', async ({ page }) => {
    expect(await page.locator('.filterbar label').count()).toBeGreaterThan(4)
    const labels = await page.locator('.filterbar label').evaluateAll((ls) => ls.map((l) => l.firstChild?.textContent?.trim()))
    test.info().annotations.push({ type: 'finding', description: `filter controls: ${labels.join(', ')}` })
    for (const present of [/^change$/i, /revert/i]) expect(labels.some((l) => present.test(l ?? ''))).toBe(true)
    for (const missing of [/zone/i, /cell/i]) expect(labels.some((l) => missing.test(l ?? ''))).toBe(false)
    await setQueue(page, 'Status', '')
    await setQueue(page, 'Reverted', 'hide')
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`al.candidate_state IS DISTINCT FROM 'TRANSIENT'`)))
    await setQueue(page, 'Reverted', 'only')
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(String(count(`al.candidate_state = 'TRANSIENT'`)))
    // API does support zone even though UI doesn't
    const c = await apiAs('analyst')
    const r = await (await c.get('/alerts?zone=INSIDE_BUFFER&limit=1')).json()
    expect(r.total).toBe(count(`al.zone='INSIDE_BUFFER'`))
  })

  test('reverted (TRANSIENT) alerts carry a badge and rank after live alerts (B3 fixed)', async ({ page }) => {
    await setQueue(page, 'Status', '')
    // severity sort: no reverted alert among the first rows while live alerts remain
    const live = count(`al.candidate_state IS DISTINCT FROM 'TRANSIENT'`)
    const firstRows = await page.locator('.alert-list li').evaluateAll((ls) => ls.slice(0, 50).map((l) => l.classList.contains('is-reverted')))
    if (live >= 50) expect(firstRows.every((r) => !r)).toBe(true)
    await setQueue(page, 'Reverted', 'only')
    const transientInTop = sql(`SELECT alert_code FROM alert WHERE candidate_state='TRANSIENT'`).map((r) => r[0])
    const uiCodes = (await page.locator('.alert-list .ai-sub.muted').allTextContents()).map((t) => t.split(' · ')[0])
    const tr = uiCodes.filter((c) => transientInTop.includes(c))
    const firstTr = tr[0]
    const row = page.locator('.alert-list li', { hasText: firstTr })
    await expect(row).toContainText(/Reverted/)
    await row.screenshot({ path: shot('03-queue-row-transient-flagged') })
    test.info().annotations.push({ type: 'info', description: `${tr.length}/${uiCodes.length} visible rows are TRANSIENT and flagged` })
  })

  test('rapid filter changes never show stale results (M1 fixed: request cancellation)', async ({ page }) => {
    // Simulate network jitter: the earlier (all-statuses) request is answered 1.5 s late.
    await page.route('**/api/alerts?**', async (route) => {
      const u = route.request().url()
      if (!u.includes('district=') && !u.includes('open_only')) await new Promise((r) => setTimeout(r, 1500))
      await route.continue()
    })
    await fb(page, 'Status').selectOption('')          // slow request (1251 rows, top 200)
    await fb(page, 'District').selectOption('Hyderabad') // fast request (10 rows) — fired immediately after
    await page.waitForTimeout(4000)
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    await page.screenshot({ path: shot('03-stale-filter-race-fixed') })
    const shown = await page.locator('.queue-head h2 .muted').textContent()
    expect(shown).toBe(String(count(`a.district_name='Hyderabad'`)))
  })

  test('filters persist across reload (sessionStorage)', async ({ page }) => {
    await setQueue(page, 'Severity', 'LOW')
    await page.reload()
    await expect(fb(page, 'Severity')).toHaveValue('LOW')
  })

  test('selecting a row opens the evidence panel and updates URL', async ({ page }) => {
    const w = watch(page)
    await page.locator('.alert-list .alert-item').first().click()
    await expect(page).toHaveURL(/#\/alert\/ALR-/)
    await expect(page.locator('.panel h2')).toBeVisible()
    await page.getByRole('button', { name: 'Close evidence panel' }).click()
    await expect(page).toHaveURL(/#\/queue/)
    expect(w.errors).toEqual([])
  })
})
