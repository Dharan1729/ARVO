import { test, expect } from '@playwright/test'
import { apiAs, shot, sql, sql1, uiLogin } from './helpers'

test.describe('Registry link review', () => {
  test('analyst sees PROPOSED count matching DB; accept + reject persist and are audited', async ({ page }) => {
    const total = Number(sql1(`SELECT count(*) FROM asset_source_link l JOIN asset a USING(asset_id) WHERE l.decision='PROPOSED' AND a.valid_to IS NULL`))
    await uiLogin(page, 'analyst')
    await page.getByRole('link', { name: 'Registry review' }).click()
    await expect(page.getByText(new RegExp(`^${total} proposed`))).toBeVisible()
    await expect(page.locator('table.data tbody tr')).toHaveCount(Math.min(200, total))
    await page.screenshot({ path: shot('10-link-review') })
    const row1 = page.locator('table.data tbody tr').first()
    const asset = (await row1.locator('td a').textContent())!.trim()
    page.once('dialog', (d) => d.accept('e2e accept'))
    await row1.getByRole('button', { name: 'Accept' }).click()
    await expect(page.locator('.toast')).toContainText('accepted')
    await expect(page.getByText(new RegExp(`^${total - 1} proposed`))).toBeVisible()
    const row2 = page.locator('table.data tbody tr').first()
    page.once('dialog', (d) => d.accept(''))
    await row2.getByRole('button', { name: 'Reject' }).click()
    await expect(page.locator('.toast')).toContainText('rejected')
    expect(Number(sql1(`SELECT count(*) FROM asset_source_link l JOIN asset a USING(asset_id) WHERE l.decision='PROPOSED' AND a.valid_to IS NULL`))).toBe(total - 2)
    expect(sql1(`SELECT decided_by FROM asset_source_link l JOIN asset a USING(asset_id) WHERE a.asset_code='${asset}' AND decision='ACCEPTED' ORDER BY decided_at DESC LIMIT 1`)).toBe('analyst')
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='asset_source_link' AND actor='analyst'`))).toBeGreaterThanOrEqual(2)
    // cancel the prompt => no change
    const before = Number(sql1(`SELECT count(*) FROM asset_source_link WHERE decision='PROPOSED'`))
    page.once('dialog', (d) => d.dismiss())
    await page.locator('table.data tbody tr').first().getByRole('button', { name: 'Accept' }).click()
    await page.waitForTimeout(800)
    expect(Number(sql1(`SELECT count(*) FROM asset_source_link WHERE decision='PROPOSED'`))).toBe(before)
  })

  test('re-deciding an already decided link is allowed (no state check) — FINDING', async () => {
    const r = sql(`SELECT a.asset_code, l.source_record_id FROM asset_source_link l JOIN asset a USING(asset_id) WHERE decision='ACCEPTED' AND decided_by='analyst' LIMIT 1`)[0]
    test.skip(!r)
    const c = await apiAs('analyst')
    const res = await c.post(`/assets/${r[0]}/source-links/${r[1]}/decision`, { data: { decision: 'ACCEPTED' } })
    test.info().annotations.push({ type: 'finding', description: `ACCEPTED -> ACCEPTED again: ${res.status()}` })
  })
})

test.describe('OGC API Features', () => {
  test('landing, conformance, collections, items GeoJSON validity, paging, bbox, single item', async () => {
    const c = await apiAs('analyst')
    const land = await (await c.get('/ogc')).json()
    expect(land.links?.length).toBeGreaterThan(0)
    const conf = await (await c.get('/ogc/conformance')).json()
    expect(conf.conformsTo.join(' ')).toContain('ogcapi-features-1/1.0/conf/core')
    const cols = await (await c.get('/ogc/collections')).json()
    expect(cols.collections.map((x: { id: string }) => x.id).sort()).toEqual(['alerts', 'assets'])
    const t0 = Date.now()
    const items = await c.get('/ogc/collections/alerts/items?limit=100')
    test.info().annotations.push({ type: 'perf', description: `ogc alerts items(100) ${Date.now() - t0} ms; content-type ${items.headers()['content-type']}` })
    const fc = await items.json()
    expect(fc.type).toBe('FeatureCollection')
    expect(fc.features.length).toBe(100)
    expect(fc.numberMatched).toBe(Number(sql1(`SELECT count(*) FROM alert`)))
    for (const f of fc.features) {
      expect(f.type).toBe('Feature')
      expect(['Polygon', 'MultiPolygon']).toContain(f.geometry.type)
      const ring = f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates[0][0]
      expect(ring[0]).toEqual(ring.at(-1))                                 // closed rings
      expect(ring[0][0]).toBeGreaterThan(76); expect(ring[0][0]).toBeLessThan(82)   // lon/lat order (Telangana)
      expect(ring[0][1]).toBeGreaterThan(15); expect(ring[0][1]).toBeLessThan(20)
    }
    const next = fc.links.find((l: { rel: string }) => l.rel === 'next')
    expect(next?.href).toContain('offset=100')
    test.info().annotations.push({ type: 'info', description: `next link: ${next?.href}` })
    const bb = await (await c.get('/ogc/collections/alerts/items?bbox=78.3,17.3,78.5,17.5&limit=1000')).json()
    const dbBb = Number(sql1(`SELECT count(*) FROM alert WHERE ST_Intersects(geom, ST_MakeEnvelope(78.3,17.3,78.5,17.5,4326))`))
    expect(bb.numberMatched ?? bb.features.length).toBe(dbBb)
    const id = fc.features[0].id
    const one = await c.get(`/ogc/collections/alerts/items/${id}`)
    expect(one.status()).toBe(200)
    expect((await one.json()).type).toBe('Feature')
    expect((await c.get('/ogc/collections/nope/items')).status()).toBe(404)
    expect((await c.get('/ogc/collections/alerts/items?bbox=1,2,3')).status()).toBe(422)
    const assets = await (await c.get('/ogc/collections/assets/items?limit=5')).json()
    expect(assets.features.length).toBe(5)
    // OGC requires 'application/geo+json'; also check landing works without auth (it doesn't — auth required)
    const anon = await (await import('@playwright/test')).request.newContext({ baseURL: 'http://localhost:8011' })
    test.info().annotations.push({ type: 'info', description: `anonymous /ogc -> ${(await anon.get('/ogc')).status()}` })
  })
})
