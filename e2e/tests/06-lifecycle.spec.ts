import { test, expect, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { ROOT, apiAs, fb, freshAlerts, resetFilters, shot, sql, sql1, uiLogin } from './helpers'

// Mutates llw_e2e only. Picks untouched NEW alerts each run so the spec is re-runnable.
test.describe.configure({ mode: 'serial' })

const status = (code: string) => sql1(`SELECT status FROM alert WHERE alert_code='${code}'`)
const PHOTO = (() => {
  const dir = path.join(ROOT, 'e2e', '.data', 'evidence')
  const d = fs.readdirSync(dir)[0]
  return path.join(dir, d, fs.readdirSync(path.join(dir, d)).find((f) => f.startsWith('chip_after'))!)
})()

async function as(page: Page, user: string) {
  if (await page.getByRole('button', { name: 'Sign out' }).isVisible().catch(() => false)) {
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  }
  await uiLogin(page, user)
}
async function openAlert(page: Page, code: string) {
  await page.goto(`/#/alert/${code}`)
  await expect(page.locator('.panel h2')).toBeVisible()
}
async function transition(page: Page, code: string, label: string, fill?: (dlg: ReturnType<Page['getByRole']>) => Promise<void>) {
  await openAlert(page, code)
  await page.locator('.panel .actions').getByRole('button', { name: label, exact: true }).click()
  const dlg = page.getByRole('dialog')
  await expect(dlg).toBeVisible()
  if (fill) await fill(dlg)
  await dlg.getByRole('button', { name: 'Confirm' }).click()
  await expect(dlg).toBeHidden()
  await expect(page.locator('.panel .toast')).toBeVisible()
}

let A = '', B = '', C = '', D = ''
const actorsFor = (code: string) => sql(`SELECT e.actor, e.action, e.after->>'status' FROM audit_event e JOIN alert al ON e.entity='alert' AND e.entity_id=al.alert_id::text WHERE al.alert_code='${code}' ORDER BY e.event_id`)

test.describe('Lifecycle', () => {
  test.beforeAll(() => {
    [A, B, C, D] = freshAlerts(4)
    expect(D).toBeTruthy()
  })

  test('lifecycle table is exposed and matches README state machine', async () => {
    const lc = await (await (await apiAs('officer')).get('/alerts/lifecycle')).json()
    expect(Object.keys(lc.transitions)).toContain('NEW')
    expect(lc.transitions.NEW.map((t: { to: string }) => t.to)).toEqual(['TRIAGED', 'MERGED'])
    expect(lc.dismiss_reasons).toEqual(['CLOUD_SHADOW', 'MISREGISTRATION', 'SEASONAL_WATER', 'AGRI_CYCLE', 'AUTHORISED_WORK', 'BOUNDARY_ERROR', 'PRE_EXISTING', 'OTHER'])
  })

  test('full happy path via UI with the correct role at each step (alert A)', async ({ page }) => {
    test.setTimeout(240_000)
    await as(page, 'officer')
    await transition(page, A, 'Desk triage', async (d) => { await d.getByLabel('Comment').fill('e2e: desk triage') })
    expect(status(A)).toBe('TRIAGED')
    await as(page, 'analyst')
    await transition(page, A, 'Request high-res imagery')
    expect(status(A)).toBe('NEEDS_HIRES')
    await transition(page, A, 'Hi-res evidence attached')
    expect(status(A)).toBe('TRIAGED')
    await as(page, 'officer')
    await openAlert(page, A)
    await page.locator('.panel .actions').getByRole('button', { name: 'Assign field verification' }).click()
    const dlg = page.getByRole('dialog')
    await dlg.getByLabel('Field inspector').selectOption('inspector')
    await dlg.getByLabel('Due by (SLA)').fill('2026-11-20')
    await page.screenshot({ path: shot('06-assign-field-dialog') })
    await dlg.getByRole('button', { name: 'Confirm' }).click()
    await expect(dlg).toBeHidden()
    expect(status(A)).toBe('ASSIGNED_FIELD')
    expect(sql1(`SELECT assignee || ' ' || to_char(due_at AT TIME ZONE 'Asia/Kolkata','YYYY-MM-DD') FROM alert WHERE alert_code='${A}'`)).toBe('inspector 2026-11-20')
    await expect(page.locator('.panel .metrics')).toContainText('inspector')
    // Field inspector: inspection with photo (far from alert -> warning), then FIELD_VERIFIED
    await as(page, 'inspector')
    await openAlert(page, A)
    await expect(page.locator('.panel .actions button')).toHaveText(['Field visit done', 'Field inspection', 'Download dossier PDF'])
    await page.locator('.panel .actions').getByRole('button', { name: 'Field inspection' }).click()
    const form = page.locator('.panel .subform')
    await form.getByLabel('Lon').fill('78.0'); await form.getByLabel('Lat').fill('17.0')   // deliberately far away
    await form.getByLabel('Finding').selectOption('STRUCTURE_PRESENT')
    await form.getByLabel('Notes').fill('e2e: structure seen on site')
    await form.getByLabel('Geotagged photos').setInputFiles(PHOTO)
    await form.getByRole('button', { name: 'Save inspection' }).click()
    await expect(page.locator('.panel .toast')).toContainText('Inspection saved with 1 photo')
    await expect(page.locator('.panel .toast')).toContainText('from the alert centroid')
    await expect(page.locator('.panel .timeline')).toContainText('captured > 100 m from alert')
    await expect(page.locator('.panel .photos img')).toHaveCount(1)
    await expect.poll(() => page.locator('.panel .photos img').evaluate((i) => (i as HTMLImageElement).naturalWidth)).toBeGreaterThan(0)
    await page.locator('.panel').screenshot({ path: shot('06-inspection-saved') })
    // uploaded file landed in the isolated data dir, not in data/
    const uri = sql1(`SELECT e.uri FROM evidence_item e JOIN alert al USING(alert_id) WHERE al.alert_code='${A}' AND kind='FIELD_PHOTO'`)!
    expect(fs.existsSync(path.join(ROOT, 'e2e', '.data', uri))).toBe(true)
    expect(fs.existsSync(path.join(ROOT, 'data', uri))).toBe(false)
    await transition(page, A, 'Field visit done')
    expect(status(A)).toBe('FIELD_VERIFIED')
    // Reviewer: review + decision
    await as(page, 'reviewer')
    await openAlert(page, A)
    await page.locator('.panel .actions').getByRole('button', { name: 'Record review' }).click()
    const rf = page.locator('.panel .subform')
    await rf.getByLabel('Stage').selectOption('FIELD')
    await rf.getByLabel('Real physical change?').selectOption('yes')
    await rf.getByLabel('Decision').fill('CONFIRMED')
    await rf.getByRole('button', { name: 'Save review' }).click()
    await expect(page.locator('.panel .toast')).toContainText('Review recorded')
    await transition(page, A, 'Suspected encroachment')
    expect(status(A)).toBe('SUSPECTED_ENCROACHMENT')
    await as(page, 'officer')
    await transition(page, A, 'Refer to authority', async (d) => { await d.getByLabel('Comment').fill('Referred to HYDRAA, letter no. E2E/1') })
    expect(status(A)).toBe('REFERRED')
    await as(page, 'reviewer')
    await transition(page, A, 'Record action taken')
    await transition(page, A, 'Close case')
    expect(status(A)).toBe('CLOSED')
    await as(page, 'analyst')
    await transition(page, A, 'Reopen (new change at same location)')
    expect(status(A)).toBe('REOPENED')
    await transition(page, A, 'Desk triage')
    await as(page, 'reviewer')
    await transition(page, A, 'Dismiss (reason)', async (d) => {
      // empty reason is blocked by native HTML 'required' validation (no custom message)
      expect(await d.getByLabel('Reason code (required)').evaluate((s) => (s as HTMLSelectElement).validity.valueMissing)).toBe(true)
      await d.getByLabel('Reason code (required)').selectOption('OTHER')
      await d.getByRole('button', { name: 'Confirm' }).click()
      await expect(d.getByRole('alert')).toContainText('comment is required for reason OTHER')
      await d.getByLabel(/Comment/).fill('e2e: other reason')
    })
    expect(status(A)).toBe('DISMISSED')
    await as(page, 'officer')
    await transition(page, A, 'Close')
    expect(status(A)).toBe('CLOSED')
    await openAlert(page, A)
    await page.locator('.panel').screenshot({ path: shot('06-happy-path-timeline'), fullPage: false })
    await page.locator('.panel .timeline').screenshot({ path: shot('06-happy-path-timeline-only') })
    // Every step is in the hash-chained audit log with the right actor
    const ev = actorsFor(A).filter((r) => r[1] === 'STATUS').map((r) => `${r[0]}:${r[2]}`)
    expect(ev).toEqual(['officer:TRIAGED', 'analyst:NEEDS_HIRES', 'analyst:TRIAGED', 'officer:ASSIGNED_FIELD', 'inspector:FIELD_VERIFIED',
      'reviewer:SUSPECTED_ENCROACHMENT', 'officer:REFERRED', 'reviewer:ACTION_RECORDED', 'reviewer:CLOSED', 'analyst:REOPENED',
      'analyst:TRIAGED', 'reviewer:DISMISSED', 'officer:CLOSED'])
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='review' AND actor='reviewer' AND after->>'alert_code'='${A}'`))).toBe(1)
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE entity='field_inspection' AND actor='inspector' AND after->>'alert_code'='${A}'`))).toBe(1)
    expect(Number(sql1(`SELECT count(*) FROM audit_event WHERE client_ip IS NULL AND entity='alert' AND action='STATUS' AND entity_id=(SELECT alert_id::text FROM alert WHERE alert_code='${A}')`))).toBe(0)
  })

  test('outcome branches: NO_ENCROACHMENT and AUTHORISED_WORK -> CLOSED (API, correct roles)', async () => {
    const off = await apiAs('officer'), insp = await apiAs('inspector'), rev = await apiAs('reviewer')
    for (const [code, outcome] of [[C, 'NO_ENCROACHMENT'], [D, 'AUTHORISED_WORK']]) {
      for (const [c, to] of [[off, 'TRIAGED'], [off, 'ASSIGNED_FIELD'], [insp, 'FIELD_VERIFIED'], [rev, outcome], [rev, 'CLOSED']] as const) {
        const r = await c.post(`/alerts/${code}/transition`, { data: { to_status: to, assignee: to === 'ASSIGNED_FIELD' ? 'inspector' : undefined } })
        expect(r.status(), `${code} -> ${to}: ${await r.text()}`).toBe(200)
      }
      expect(status(code)).toBe('CLOSED')
    }
  })

  test('merge as duplicate via UI; MERGED is terminal', async ({ page }) => {
    await as(page, 'officer')
    // C was CLOSED by an earlier test: merging into a resolved alert is refused (merge fix); use an open target
    expect(status(C)).toBe('CLOSED')
    const [target] = freshAlerts(1, `al.alert_code <> '${B}'`)
    await transition(page, B, 'Merge as duplicate', async (d) => { await d.getByLabel('Duplicate of alert code (required)').fill(target) })
    expect(status(B)).toBe('MERGED')
    expect(sql1(`SELECT m.alert_code FROM alert a JOIN alert m ON m.alert_id=a.merged_into WHERE a.alert_code='${B}'`)).toBe(target)
    await openAlert(page, B)
    await expect(page.locator('.panel .actions button')).toHaveText(['Record review', 'Field inspection', 'Download dossier PDF'])
    // Merged-into is in the API package but is it visible?
    const shown = await page.locator('.panel').textContent()
    test.info().annotations.push({ type: 'finding', description: `merged alert panel mentions target ${target}: ${shown?.includes(target)}` })
  })

  test('illegal transitions and validation are enforced (API)', async () => {
    const [x, y] = freshAlerts(2)
    const off = await apiAs('officer'), rev = await apiAs('reviewer'), adm = await apiAs('admin')
    const post = async (c: typeof off, code: string, body: object) => c.post(`/alerts/${code}/transition`, { data: body })
    expect((await post(off, x, { to_status: 'CLOSED' })).status()).toBe(409)                 // NEW -> CLOSED not allowed
    expect((await post(adm, x, { to_status: 'FIELD_VERIFIED' })).status()).toBe(409)        // even ADMIN can't skip
    expect((await post(off, x, { to_status: 'BOGUS' })).status()).toBe(422)
    expect((await post(off, x, { to_status: 'TRIAGED', expected_status: 'TRIAGED' })).status()).toBe(409)  // optimistic concurrency
    expect((await post(off, x, { to_status: 'MERGED', merged_into: x })).status()).toBe(422)  // merge into itself
    expect((await post(off, x, { to_status: 'MERGED' })).status()).toBe(422)
    expect((await post(off, x, { to_status: 'TRIAGED' })).status()).toBe(200)
    expect((await post(off, x, { to_status: 'DISMISSED' })).status()).toBe(422)               // reason required
    expect((await post(off, x, { to_status: 'DISMISSED', reason_code: 'NOPE' })).status()).toBe(422)
    expect((await post(off, x, { to_status: 'DISMISSED', reason_code: 'OTHER' })).status()).toBe(422)  // OTHER needs comment
    expect((await post(off, x, { to_status: 'ASSIGNED_FIELD', assignee: 'ghost' })).status()).toBe(422)
    expect((await post(rev, x, { to_status: 'NEEDS_HIRES' })).status()).toBe(403)           // reviewer can't request hi-res
    // Assign field to someone who is NOT a field inspector (e.g. auditor) — accepted? (FINDING if 200)
    const r = await post(off, x, { to_status: 'ASSIGNED_FIELD', assignee: 'auditor' })
    test.info().annotations.push({ type: 'finding', description: `ASSIGNED_FIELD with assignee=auditor -> ${r.status()}` })
    // inspection validation: bad type, bad checklist JSON
    const insp = await apiAs('inspector')
    const bad = await insp.post(`/alerts/${y}/inspection`, { multipart: { lon: '78.4', lat: '17.4', photos: { name: 'x.txt', mimeType: 'text/plain', buffer: Buffer.from('hello') } } })
    expect(bad.status()).toBe(415)
    const badJson = await insp.post(`/alerts/${y}/inspection`, { multipart: { lon: '78.4', lat: '17.4', checklist: '{nope' } })
    expect(badJson.status()).toBe(422)
    const badLat = await insp.post(`/alerts/${y}/inspection`, { multipart: { lon: '78.4', lat: '123' } })
    expect(badLat.status()).toBe(422)
    // spoofed content-type: a text file labelled image/png is accepted as a "photo" (no magic-byte check) — FINDING
    const spoof = await insp.post(`/alerts/${y}/inspection`, { multipart: { lon: '78.4', lat: '17.4', photos: { name: 'evil.png', mimeType: 'image/png', buffer: Buffer.from('<script>alert(1)</script>') } } })
    test.info().annotations.push({ type: 'finding', description: `non-image bytes uploaded as image/png -> ${spoof.status()}` })
  })

  test('bulk triage via UI (select rows) + bulk assign on NEW alerts reports per-alert failures', async ({ page }) => {
    const asset = sql1(`SELECT a.asset_code FROM alert al JOIN asset a USING(asset_id) WHERE al.status='NEW'
                        AND NOT EXISTS (SELECT 1 FROM alert_transition t WHERE t.alert_id=al.alert_id)
                        GROUP BY 1 HAVING count(*) BETWEEN 3 AND 6 AND count(*) = (SELECT count(*) FROM alert x JOIN asset y USING(asset_id) WHERE y.asset_code=a.asset_code) ORDER BY count(*) DESC, 1 LIMIT 1`)!
    const expected = sql1(`SELECT count(*) FROM alert al JOIN asset a USING(asset_id) WHERE a.asset_code='${asset}'`)!
    await as(page, 'analyst')
    await resetFilters(page); await page.reload()
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(/\d+/)   // let the initial load land first (see stale-response bug)
    await page.waitForTimeout(1500)
    await fb(page, 'Search').fill(asset)
    await expect(page.locator('.queue-head h2 .muted')).toHaveText(expected)
    await page.waitForTimeout(500)
    const rows = page.locator('.alert-list > li')
    const n = await rows.count()
    const codes = (await page.locator('.alert-list .ai-sub.muted').allTextContents()).map((t) => t.split(' · ')[0])
    // bulk "Assign field…" on NEW alerts: not allowed (NEW -> ASSIGNED_FIELD), should report failures
    await page.getByRole('checkbox', { name: `Select ${codes[0]}` }).check()
    await page.getByRole('checkbox', { name: `Select ${codes[1]}` }).check()
    await page.getByRole('button', { name: 'Assign field…' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
    await expect(page.locator('.queue .toast')).toContainText('0 moved')
    await page.locator('.queue').screenshot({ path: shot('06-bulk-assign-failures') })
    // bulk triage all rows of this asset
    await page.getByRole('checkbox', { name: 'Select all' }).check()
    await expect(page.locator('.bulkbar')).toContainText(String(n))
    await page.getByRole('button', { name: 'Triage', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
    await expect(page.locator('.queue .toast')).toContainText(`${n} moved to Triaged`)
    for (const c of codes) expect(status(c)).toBe('TRIAGED')
    // bulk dismiss: reason required client-side
    await fb(page, 'Status').selectOption('TRIAGED')
    await page.waitForTimeout(800)
    await page.getByRole('checkbox', { name: `Select ${codes[0]}` }).check()
    await page.getByRole('button', { name: 'Dismiss…' }).click()
    const d = page.getByRole('dialog')
    await d.getByLabel('Reason code (required)').selectOption('SEASONAL_WATER')
    await d.getByRole('button', { name: 'Confirm' }).click()
    await expect(page.locator('.queue .toast')).toContainText(/1 moved to Dismissed|→ Dismissed/)
    expect(status(codes[0])).toBe('DISMISSED')
    expect(sql1(`SELECT reason_code FROM alert_transition t JOIN alert al USING(alert_id) WHERE al.alert_code='${codes[0]}' ORDER BY at DESC LIMIT 1`)).toBe('SEASONAL_WATER')
  })

  test('UI keeps stale allowed actions when another user changed status (409 surfaced)', async ({ page }) => {
    const [x] = freshAlerts(1)
    await as(page, 'officer')
    await openAlert(page, x)
    // someone else triages it meanwhile
    await (await apiAs('analyst')).post(`/alerts/${x}/transition`, { data: { to_status: 'TRIAGED' } })
    await page.locator('.panel .actions').getByRole('button', { name: 'Desk triage', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
    await expect(page.getByRole('dialog').getByRole('alert')).toContainText('not allowed')
    await page.getByRole('dialog').screenshot({ path: shot('06-conflict-409') })
  })

  test('referral record (authority, reference no., outcome) — NOT IMPLEMENTED (status only)', async () => {
    const paths = Object.keys((await (await (await apiAs('admin')).get('/openapi.json')).json()).paths)
    expect(paths.some((p) => p.includes('referral'))).toBe(false)
    expect(Number(sql1(`SELECT count(*) FROM referral`))).toBe(0)
  })
})
