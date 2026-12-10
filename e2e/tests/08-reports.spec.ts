import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { apiAs, shot, sql, sql1, uiLogin, watch } from './helpers'

const ART = path.join(__dirname, '..', 'artifacts')
const PY = '~/Desktop/ARVO/.venv/bin/python'
/** Extract text from a PDF with pypdf (from the project venv). */
function pdfText(file: string): { pages: number; text: string } {
  const out = execFileSync(PY, ['-I', '-c', `import sys,json,pypdf;r=pypdf.PdfReader(sys.argv[1]);print(json.dumps({"pages":len(r.pages),"text":"\\n".join(p.extract_text() or "" for p in r.pages)}))`, file], { encoding: 'utf8' })
  return JSON.parse(out)
}

test.describe('Reports & dossiers', () => {
  test('dossier PDF download from evidence panel; contents match DB; verification code resolves', async ({ page }) => {
    const w = watch(page)
    const code = sql1(`SELECT alert_code FROM alert WHERE candidate_state='ALERTED' AND change_type='BUILT' ORDER BY severity DESC LIMIT 1 OFFSET 2`)!
    await uiLogin(page, 'officer')
    await page.goto(`/#/alert/${code}`)
    await expect(page.locator('.panel h2')).toBeVisible()
    const dl = page.waitForEvent('download')
    const t0 = Date.now()
    await page.getByRole('button', { name: 'Download dossier PDF' }).click()
    const d = await dl
    const file = path.join(ART, `${code}_dossier.pdf`)
    await d.saveAs(file)
    await expect(page.locator('.panel .toast')).toContainText('verification code')
    const vcode = (await page.locator('.panel .toast').textContent())!.match(/verification code (\S+)/)![1]
    test.info().annotations.push({ type: 'perf', description: `dossier ${Date.now() - t0} ms, ${fs.statSync(file).size} bytes` })
    expect(d.suggestedFilename()).toBe(`${code}_dossier.pdf`)
    const { pages, text } = pdfText(file)
    const row = sql(`SELECT a.asset_code, al.change_type, round(al.area_m2)::int, al.status, al.zone FROM alert al JOIN asset a USING(asset_id) WHERE alert_code='${code}'`)[0]
    test.info().annotations.push({ type: 'info', description: `dossier pages ${pages}; first 400 chars: ${text.slice(0, 400).replace(/\s+/g, ' ')}` })
    expect(pages).toBeGreaterThanOrEqual(1)
    expect(text).toContain(code)
    expect(text).toContain(row[0])                 // asset code
    expect(text).toContain(vcode)
    expect(text.toLowerCase()).toContain('not a legal determination')
    fs.writeFileSync(path.join(ART, `${code}_dossier.txt`), text)
    // verification endpoint (SA-7)
    const c = await apiAs('auditor')
    const v = await (await c.get(`/dossiers/verify/${vcode}`)).json()
    expect(v.alert_code).toBe(code)
    expect(v.generated_by).toBe('officer')
    const sha = execFileSync('shasum', ['-a', '256', file], { encoding: 'utf8' }).split(' ')[0]
    expect(v.pdf_sha256).toBe(sha)
    expect((await c.get('/dossiers/verify/NOPE-NOPE')).status()).toBe(404)
    // export is audited
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='alert_dossier' AND after->>'verification_code'='${vcode}' AND actor='officer'`))).toBe(1)
    // UI has no place to enter / check a verification code
    await expect(page.getByRole('textbox', { name: /verif/i })).toHaveCount(0)
    expect(w.errors).toEqual([])
  })

  test('dossier verification exposes other jurisdictions\' alert codes to any user (FINDING)', async () => {
    const vcode = sql1(`SELECT e.after->>'verification_code' FROM audit_event e WHERE entity='alert_dossier' AND entity_id NOT IN (SELECT alert_code FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name='Hyderabad') ORDER BY event_id DESC LIMIT 1`)
    test.skip(!vcode, 'no dossier yet')
    const r = await (await apiAs('officer2')).get(`/dossiers/verify/${vcode}`)
    test.info().annotations.push({ type: 'finding', description: `officer2 verifying an out-of-jurisdiction dossier -> ${r.status()} ${await r.text()}` })
  })

  test('monthly report page: KPIs match DB for a month with alerts; PDF downloads and matches', async ({ page }) => {
    await uiLogin(page, 'senior')
    await page.getByRole('link', { name: 'Monthly report' }).click()
    await expect(page.getByRole('heading', { name: 'Monthly report' })).toBeVisible()
    const def = await page.getByLabel('Month').inputValue()
    test.info().annotations.push({ type: 'info', description: `default month ${def}` })
    const month = '2026-08'
    await expect(page.locator('.kpi').first()).toBeVisible()          // let the default month load first
    const resp = page.waitForResponse((r) => r.url().includes(`/api/reports/monthly?month=${month}`))
    await page.getByLabel('Month').selectOption(month)
    await resp; await page.waitForTimeout(500)
    const n = Number(sql1(`SELECT count(*) FROM alert WHERE to_char(monitoring_month,'YYYY-MM')='${month}'`))
    await expect(page.locator('.kpi').first()).toContainText(String(n))
    await expect(page.getByRole('heading', { name: `1. New alerts (${n})` })).toBeVisible()
    const noObs = await page.getByRole('heading', { name: /4\. Monitored assets without a usable observation/ }).textContent()
    await page.screenshot({ path: shot('08-monthly-report'), fullPage: true })
    const dl = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Download PDF' }).click()
    const d = await dl
    const file = path.join(ART, `monthly_${month}.pdf`)
    await d.saveAs(file)
    const { pages, text } = pdfText(file)
    fs.writeFileSync(path.join(ART, `monthly_${month}.txt`), text)
    test.info().annotations.push({ type: 'info', description: `monthly pdf ${pages} pages; ${noObs}; first 300: ${text.slice(0, 300).replace(/\s+/g, ' ')}` })
    expect(text).toContain(month)
    const someCode = sql1(`SELECT alert_code FROM alert WHERE to_char(monitoring_month,'YYYY-MM')='${month}' ORDER BY severity DESC LIMIT 1`)!
    expect(text).toContain(someCode)
  })

  test('monthly report: month dropdown covers only last 24 months; default month', async ({ page }) => {
    await uiLogin(page, 'officer')
    await page.goto('/#/reports')
    const opts = await page.getByLabel('Month').locator('option').allTextContents()
    test.info().annotations.push({ type: 'finding', description: `report months ${opts.at(-1)}..${opts[0]} (${opts.length}); alerts exist from 2023-05` })
    expect(opts).not.toContain('2023-11')
  })

  test('monthly report district filter + status changes section reflects lifecycle actions', async () => {
    const c = await apiAs('officer')
    const now = new Date(); const m = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
    const rep = await (await c.get(`/reports/monthly?month=${m}`)).json()
    const db = Number(sql1(`SELECT count(*) FROM alert_transition WHERE at >= date_trunc('month', now())`))
    expect(rep.summary.status_changes).toBe(db)
    const rr = await (await c.get(`/reports/monthly?month=2026-08&district=Siddipet`)).json()
    for (const a of rr.new_alerts) expect(a.district).toBe('Siddipet')
    expect(rr.new_alerts.length).toBe(Number(sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE a.district_name='Siddipet' AND to_char(monitoring_month,'YYYY-MM')='2026-08'`)))
    // bad month
    expect((await c.get('/reports/monthly?month=2026-13')).status()).toBe(422)
  })

  test('per-asset timeline dossier (J5) — NOT IMPLEMENTED; CSV/KML/Shapefile export — NOT IMPLEMENTED', async () => {
    const paths = Object.keys((await (await (await apiAs('admin')).get('/openapi.json')).json()).paths)
    test.info().annotations.push({ type: 'finding', description: `export-ish paths: ${paths.filter((p) => /pdf|csv|kml|shp|export|dossier/.test(p)).join(', ')}` })
    expect(paths.some((p) => p.startsWith('/assets/') && p.includes('dossier'))).toBe(false)
    expect(paths.some((p) => /csv|kml|shp/.test(p))).toBe(false)
  })
})
