import { test, expect } from '@playwright/test'
import { queueTotal, resetFilters, shot, sql, sql1, uiLogin, watch } from './helpers'

test.describe('Map', () => {
  test('basemap + vector-tile boundaries + alert polygons render; no console errors', async ({ page }) => {
    const w = watch(page)
    const tiles: string[] = []; const osm: number[] = []
    page.on('response', (r) => {
      if (r.url().includes('/tiles/llw_boundary_tiles/')) tiles.push(`${r.status()}`)
      if (r.url().includes('tile.openstreetmap.org')) osm.push(r.status())
    })
    const geo = page.waitForResponse((r) => r.url().includes('format=centroids'))
    const t0 = Date.now()
    await uiLogin(page, 'analyst')
    await resetFilters(page); await page.reload()
    const g = await (await geo).json()
    await expect(page.locator('.map-legend')).toContainText('Boundaries: vector tiles')
    await page.waitForTimeout(2500)
    test.info().annotations.push({ type: 'perf', description: `login->map with alerts ${Date.now() - t0} ms; alert points ${g.features.length} of numberMatched ${g.numberMatched}` })
    expect(osm.length).toBeGreaterThan(0)
    expect(osm.every((s) => s === 200)).toBe(true)
    expect(tiles.length).toBeGreaterThan(0)
    await page.locator('.mapwrap').screenshot({ path: shot('04-map-overview') })
    // The only expected failures: GET /api/me or /api/auth/session -> 401 on the login screen (StrictMode fires twice)
    const unexpected = w.bad.filter((b) => !/401 GET .*\/api\/(me|auth\/session)$/.test(b))
    test.info().annotations.push({ type: 'info', description: `failed requests: ${w.bad.join(' | ')}` })
    expect(unexpected, 'failed requests').toEqual([])
    expect(w.errors.filter((e) => !e.includes('401')), 'console errors').toEqual([])
  })

  test('map shows every matching alert as a point (M2 fixed)', async ({ page }) => {
    const geo = page.waitForResponse((r) => r.url().includes('format=centroids'))
    await uiLogin(page, 'analyst')
    await resetFilters(page); await page.reload()
    const g = await (await geo).json()
    const total = await queueTotal(page)
    test.info().annotations.push({ type: 'info', description: `map shows ${g.features.length} alert points; queue total ${total}; numberMatched ${g.numberMatched}; ${JSON.stringify(g).length} bytes` })
    expect(g.features.length).toBe(total)
    expect(g.features.every((f: { geometry: { type: string } }) => f.geometry.type === 'Point')).toBe(true)
  })

  test('selecting alert zooms map + highlight; clicking its point selects alert', async ({ page }) => {
    const w = watch(page)
    await uiLogin(page, 'analyst')
    await resetFilters(page)
    // compact alert whose bbox centre lies inside the polygon (many alert polygons are pixel-speckled)
    const code = sql1(`SELECT alert_code FROM alert WHERE area_m2 > 5000 AND ST_NumGeometries(geom)=1
                       AND ST_Contains(geom, ST_Buffer(ST_Centroid(ST_Envelope(geom)), 0.0003))
                       AND ST_DWithin(ST_PointOnSurface(geom), ST_Centroid(ST_Envelope(geom)), 0.00008)
                       ORDER BY area_m2 DESC LIMIT 1`)!      // its map point sits at the centre of the zoomed view
    await page.goto(`/#/alert/${code}`)
    await expect(page.locator('.panel h2')).toBeVisible()
    await page.waitForTimeout(2500)
    await page.locator('.mapwrap').screenshot({ path: shot('04-map-selected-alert') })
    const scaleSel = await page.locator('.maplibregl-ctrl-scale').textContent()
    expect(scaleSel).toMatch(/\d+\W?m$/)                 // zoomed to metres scale
    // close the panel, then click exactly on the alert's map point (projected through the dev-only map hook)
    await page.getByRole('button', { name: 'Close evidence panel' }).click()
    await expect(page).toHaveURL(/#\/queue/)
    await page.waitForTimeout(1200)
    const [lon, lat] = sql(`SELECT ST_X(ST_PointOnSurface(geom)), ST_Y(ST_PointOnSurface(geom)) FROM alert WHERE alert_code='${code}'`)[0].map(Number)
    const px = await page.evaluate(([x, y]) => {
      const m = (window as unknown as { __llwMap: { project: (c: [number, number]) => { x: number; y: number } } }).__llwMap
      return m.project([x, y])
    }, [lon, lat] as [number, number])
    const box = (await page.locator('.mapwrap .map').boundingBox())!
    await page.mouse.click(box.x + px.x, box.y + px.y)
    await expect(page).toHaveURL(/#\/alert\/ALR-/)
    test.info().annotations.push({ type: 'info', description: `clicked centre after ${code}: ${page.url().split('#')[1]}` })
    expect(w.errors).toEqual([])
  })

  test('zoom / pan controls work', async ({ page }) => {
    await uiLogin(page, 'analyst')
    await page.waitForTimeout(1500)
    const s0 = await page.locator('.maplibregl-ctrl-scale').textContent()
    await page.getByRole('button', { name: 'Zoom in' }).click()
    await page.getByRole('button', { name: 'Zoom in' }).click()
    await page.waitForTimeout(800)
    const s1 = await page.locator('.maplibregl-ctrl-scale').textContent()
    expect(s1).not.toBe(s0)
    const box = (await page.locator('.mapwrap .map').boundingBox())!
    await page.mouse.move(box.x + 300, box.y + 300); await page.mouse.down()
    await page.mouse.move(box.x + 500, box.y + 400, { steps: 8 }); await page.mouse.up()
    await page.getByRole('button', { name: 'Zoom out' }).click()
  })

  test('basemap switch to Esri imagery loads tiles', async ({ page }) => {
    const esri: number[] = []
    page.on('response', (r) => { if (r.url().includes('arcgisonline.com')) esri.push(r.status()) })
    await uiLogin(page, 'analyst')
    await page.getByLabel('Basemap').selectOption('esri')
    await page.waitForTimeout(2500)
    expect(esri.length).toBeGreaterThan(0)
    expect(esri.every((s) => s === 200)).toBe(true)
    await page.locator('.mapwrap').screenshot({ path: shot('04-map-esri') })
    await page.getByLabel('Basemap').selectOption('osm')   // restore (persisted in localStorage)
  })

  test('GeoJSON boundary fallback when tile server is unavailable (zoom >= 11)', async ({ page }) => {
    await page.route('**/tiles/catalog', (r) => r.fulfill({ status: 502, body: 'down' }))
    const bnd: string[] = []
    page.on('response', (r) => { if (r.url().includes('/api/map/boundaries')) bnd.push(String(r.status())) })
    await uiLogin(page, 'analyst')
    await expect(page.locator('.map-legend')).toContainText('API GeoJSON (zoom ≥ 11)')
    const code = sql1(`SELECT alert_code FROM alert ORDER BY area_m2 DESC LIMIT 1`)!
    await page.goto(`/#/alert/${code}`)
    await page.waitForTimeout(3000)
    expect(bnd.length).toBeGreaterThan(0)
    expect(bnd.every((s) => s === '200')).toBe(true)
    await page.locator('.mapwrap').screenshot({ path: shot('04-map-geojson-fallback') })
  })

  test('layer toggles (assets by status, alerts on/off, boundary types) — NOT IMPLEMENTED', async ({ page }) => {
    await uiLogin(page, 'analyst')
    const toggles = page.locator('.map-legend input[type=checkbox]')
    expect(await toggles.count()).toBe(0)
  })
})
