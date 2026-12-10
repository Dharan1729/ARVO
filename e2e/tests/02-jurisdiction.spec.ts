import { test, expect, request as pwRequest } from '@playwright/test'
import { API, apiAs, resetFilters, queueTotal, shot, sql, sql1, uiLogin, token } from './helpers'

// officer2 = MONITORING_OFFICER scoped to the first district (Hyderabad).
const HYD = () => Number(sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE lower(a.district_name)='hyderabad' OR lower(al.district_code)='hyderabad'`))
const outsideAlert = () => sql1(`SELECT al.alert_code FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name <> 'Hyderabad' ORDER BY 1 LIMIT 1`)!
const insideAlert = () => sql1(`SELECT al.alert_code FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name = 'Hyderabad' ORDER BY 1 LIMIT 1`)!

test.describe('Jurisdiction scoping (officer2 = Hyderabad only)', () => {
  test('queue shows only Hyderabad alerts, count matches DB', async ({ page }) => {
    await uiLogin(page, 'officer2')
    await resetFilters(page); await page.reload()
    await page.getByLabel('Status').selectOption('')
    const n = await queueTotal(page)
    expect(n).toBe(HYD())
    const subs = await page.locator('.alert-list .ai-sub.muted').allTextContents()
    expect(subs.length).toBe(n)
    for (const s of subs) expect(s).toContain('Hyderabad')
    // District filter only offers Hyderabad
    const opts = await page.getByLabel('District').locator('option').allTextContents()
    expect(opts).toEqual(['All', 'Hyderabad'])
    await page.screenshot({ path: shot('02-officer2-queue') })
  })

  test('API: list, detail, evidence, geojson, stats, reports, OGC, assets, boundaries are scoped', async () => {
    const c = await apiAs('officer2')
    const out = outsideAlert(), ins = insideAlert()
    expect((await (await c.get('/alerts?limit=1000')).json()).total).toBe(HYD())
    expect((await c.get(`/alerts/${out}`)).status()).toBe(404)                       // no existence leak
    expect((await c.get(`/alerts/${ins}`)).status()).toBe(200)
    expect((await c.get(`/alerts/${out}/dossier.pdf`)).status()).toBe(404)
    const evOut = sql1(`SELECT e.uri FROM evidence_item e JOIN alert al USING(alert_id) WHERE al.alert_code='${out}' AND kind='CHIP_AFTER'`)
    if (evOut) expect((await c.get('/' + evOut)).status()).toBe(404)
    const evIn = sql1(`SELECT e.uri FROM evidence_item e JOIN alert al USING(alert_id) WHERE al.alert_code='${ins}' AND kind='TIMESERIES'`)
    expect((await c.get('/' + evIn)).status()).toBe(200)
    const gj = await (await c.get('/alerts?format=geojson&limit=1000')).json()
    expect(gj.features.length).toBe(HYD())
    const ov = await (await c.get('/stats/overview')).json()
    expect(ov.alerts.total).toBe(HYD())
    expect(ov.alerts.by_district.map((d: { district: string }) => d.district)).toEqual(['Hyderabad'])
    const dists = await (await c.get('/stats/districts')).json()
    expect(dists.map((d: { name: string }) => d.name)).toEqual(['Hyderabad'])
    const rep = await (await c.get('/reports/monthly?month=2026-10')).json()
    for (const a of rep.new_alerts) expect(a.district).toBe('Hyderabad')
    for (const a of rep.assets_without_usable_observation) expect(a.district).toBe('Hyderabad')
    const repOther = await c.get('/reports/monthly?month=2026-10&district=Rangareddy')
    expect((await repOther.json()).new_alerts?.length ?? 0).toBe(0)
    const ogcA = await (await c.get('/ogc/collections/alerts/items?limit=1000')).json()
    expect(ogcA.numberMatched ?? ogcA.features.length).toBe(HYD())
    expect((await c.get(`/ogc/collections/alerts/items/${out}`)).status()).toBe(404)
    const ogcS = await (await c.get('/ogc/collections/assets/items?limit=1000')).json()
    for (const f of ogcS.features) expect(f.properties.district_name ?? f.properties.district).toBe('Hyderabad')
    const assets = await (await c.get('/assets?limit=1000')).json()
    for (const a of assets.items) expect(a.district_name).toBe('Hyderabad')
    const outAsset = sql1(`SELECT asset_code FROM asset WHERE district_name='Rangareddy' LIMIT 1`)
    expect((await c.get(`/assets/${outAsset}`)).status()).toBe(404)
    expect((await c.get(`/assets/${outAsset}/timeseries`)).status()).toBe(404)
    const bnd = await (await c.get('/map/boundaries?bbox=77,16,80,19&limit=20000')).json()
    const codes = new Set(bnd.features.map((f: { properties: { asset_code: string } }) => f.properties.asset_code))
    const hydAssets = new Set(sql(`SELECT asset_code FROM asset WHERE district_name='Hyderabad'`).map((r) => r[0]))
    for (const code of codes) expect(hydAssets.has(code as string)).toBe(true)
    const links = await (await c.get('/source-links?limit=1000')).json()
    for (const l of links.items) expect(l.district_name).toBe('Hyderabad')
  })

  test('officer2 cannot transition / review an alert outside jurisdiction (404)', async () => {
    const c = await apiAs('officer2')
    const out = outsideAlert()
    expect((await c.post(`/alerts/${out}/transition`, { data: { to_status: 'TRIAGED' } })).status()).toBe(404)
    expect((await c.post(`/alerts/${out}/review`, { data: { stage: 'DESK' } })).status()).toBe(404)
    const bulk = await (await c.post('/alerts/bulk-transition', { data: { to_status: 'TRIAGED', alert_codes: [out] } })).json()
    expect(bulk.applied).toBe(0)
    expect(bulk.results[0].status_code).toBe(404)
    // MERGE into an alert outside jurisdiction must not be possible either
    const ins = sql1(`SELECT al.alert_code FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name='Hyderabad' AND al.status='NEW' ORDER BY 1 DESC LIMIT 1`)!
    const m = await c.post(`/alerts/${ins}/transition`, { data: { to_status: 'MERGED', merged_into: out, expected_status: 'NEW' } })
    expect(m.status()).toBe(404)
  })

  test('UI deep link to an out-of-jurisdiction alert shows "not found"', async ({ page }) => {
    await uiLogin(page, 'officer2')
    await page.goto(`/#/alert/${outsideAlert()}`)
    await expect(page.locator('.panel .error')).toContainText('not found')
    await page.screenshot({ path: shot('02-officer2-deeplink-outside') })
  })

  test('map shows only in-scope alerts for officer2', async ({ page }) => {
    const geo: number[] = []
    page.on('response', async (r) => {
      if (r.url().includes('/api/alerts?') && r.url().includes('format=geojson')) geo.push((await r.json()).features.length)
    })
    await uiLogin(page, 'officer2')
    await page.waitForTimeout(2000)
    expect(geo.at(-1)).toBeLessThanOrEqual(HYD())
  })

  test('vector tiles (/tiles, Martin) are NOT jurisdiction-filtered and expose extra tables — FINDING', async () => {
    // Through the dev proxy /tiles has no auth at all; in prod nginx auth_request checks login only.
    const anon = await pwRequest.newContext({ baseURL: 'http://localhost:5174' })
    const cat = await anon.get('/tiles/catalog')
    const sources = Object.keys((await cat.json()).tiles)
    test.info().annotations.push({ type: 'finding', description: `anonymous /tiles/catalog ${cat.status()} sources: ${sources.join(',')}` })
    // Tile over a non-Hyderabad alert (Rangareddy) at z12: anonymous request returns data
    const [lon, lat] = sql(`SELECT ST_X(ST_PointOnSurface(al.geom)), ST_Y(ST_PointOnSurface(al.geom)) FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name='Rangareddy' LIMIT 1`)[0].map(Number)
    const z = 12, x = Math.floor((lon + 180) / 360 * 2 ** z)
    const y = Math.floor((1 - Math.log(Math.tan(lat * Math.PI / 180) + 1 / Math.cos(lat * Math.PI / 180)) / Math.PI) / 2 * 2 ** z)
    for (const src of ['alert', 'llw_boundary_tiles', 'field_inspection', 'evidence_item']) {
      const r = await anon.get(`/tiles/${src}/${z}/${x}/${y}`)
      test.info().annotations.push({ type: 'finding', description: `anon /tiles/${src}/${z}/${x}/${y} -> ${r.status()} ${(await r.body()).length} bytes` })
    }
    const r = await anon.get(`/tiles/alert/${z}/${x}/${y}`)
    expect(r.status()).toBe(200)
    expect((await r.body()).length).toBeGreaterThan(0)
    expect(sources).toContain('alert')
    await anon.dispose()
    // API auth_check (used by nginx auth_request) accepts officer2 — no tile-level scoping exists
    const c = await pwRequest.newContext({ baseURL: API, extraHTTPHeaders: { Authorization: `Bearer ${await token('officer2')}` } })
    expect((await c.get('/auth/check')).status()).toBe(204)
  })
})
