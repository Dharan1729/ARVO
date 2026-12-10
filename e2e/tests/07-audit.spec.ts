import { test, expect } from '@playwright/test'
import { apiAs, shot, sql, sql1, uiLogin, watch } from './helpers'

test.describe('Audit trail', () => {
  test('audit view loads for auditor; verify reports the chain intact, legacy forks acknowledged (B1 fixed)', async ({ page }) => {
    const w = watch(page)
    await uiLogin(page, 'auditor')
    await page.getByRole('link', { name: 'Audit trail' }).click()
    await expect(page.getByRole('heading', { name: 'Audit trail' })).toBeVisible()
    await expect(page.getByText(/events, newest first; showing 1–200/)).toBeVisible()
    const t0 = Date.now()
    await page.getByRole('button', { name: 'Verify hash-chain integrity' }).click()
    const box = page.locator('.verify')
    await expect(box).toBeVisible()
    test.info().annotations.push({ type: 'perf', description: `verify ${Date.now() - t0} ms` })
    await page.screenshot({ path: shot('07-audit-verify') })
    const v = await (await (await apiAs('auditor')).get('/audit/verify')).json()
    test.info().annotations.push({ type: 'finding', description: `verify ok=${v.ok} events=${v.events} forks=${v.forked_at_event_ids.length} mismatch=${v.hash_mismatch_event_ids.length} dangling=${v.dangling_prev_hash_event_ids.length}` })
    expect(v.hash_mismatch_event_ids).toEqual([])            // no tampered rows
    expect(v.dangling_prev_hash_event_ids).toEqual([])
    // Forks (two rows sharing the same prev_hash) came from concurrent pipeline inserts BEFORE any e2e action;
    // the real `llw` DB has the same 42 forks. The UI therefore shows "Integrity problem detected".
    const forkActors = sql(`SELECT DISTINCT actor FROM audit_event WHERE event_id = ANY('{${v.forked_at_event_ids.join(',')}}'::bigint[])`).map((r) => r[0])
    test.info().annotations.push({ type: 'finding', description: `fork rows' actors: ${forkActors.join(',')}` })
    expect(forkActors.every((a) => a === 'llw.change' || a === 'pipeline')).toBe(true)
    expect(v.ok).toBe(true)
    expect(v.forked_at_event_ids).toEqual([])
    expect(v.legacy_race_forks_acknowledged).toBe(42)
    await expect(box).toContainText('Chain intact')
    await expect(box).toContainText('42 legacy forks')
    expect(w.errors).toEqual([])
  })

  test('no forks/tampering introduced by e2e API/UI actions (forks only from pipeline)', async () => {
    const v = await (await (await apiAs('auditor')).get('/audit/verify')).json()
    // llw_e2e was cloned from llw when max(event_id) was 10799; everything after that is e2e activity
    const firstE2E = 10800
    const forksAfter = v.forked_at_event_ids.filter((id: number) => id >= firstE2E)
    test.info().annotations.push({ type: 'finding', description: `forks at/after first user event #${firstE2E}: ${forksAfter.join(',') || 'none'}` })
    expect(forksAfter).toEqual([])
    expect(v.hash_mismatch_event_ids).toEqual([])
  })

  test('append-only: UPDATE/DELETE on audit_event are rejected by the DB', async () => {
    let msg = ''
    try { sql(`UPDATE audit_event SET actor='x' WHERE event_id=(SELECT max(event_id) FROM audit_event)`) } catch (e) { msg = String(e) }
    expect(msg).toContain('append-only')
    msg = ''
    try { sql(`DELETE FROM audit_event WHERE event_id=(SELECT max(event_id) FROM audit_event)`) } catch (e) { msg = String(e) }
    expect(msg).toContain('append-only')
  })

  test('filter by alert code returns that alert\'s full history; actor attribution correct', async ({ page }) => {
    const code = sql1(`SELECT al.alert_code FROM alert al JOIN alert_transition t USING(alert_id) GROUP BY 1 ORDER BY count(*) DESC LIMIT 1`)
    test.skip(!code, 'no transitions yet (run 06-lifecycle first)')
    await uiLogin(page, 'auditor')
    await page.goto('/#/audit')
    await page.locator('form.filterbar select').first().selectOption('alert')
    await expect(page.locator('table.data tbody tr').first()).toBeVisible()
    await page.getByLabel('Entity id / alert code').fill(code!)
    const resp = page.waitForResponse((r) => r.url().includes('/api/audit?') && r.url().includes(code!))
    await page.getByRole('button', { name: 'Filter' }).click()
    await resp; await page.waitForTimeout(500)
    await expect(page.locator('table.data tbody tr').first()).toContainText(code!)
    const rows = await page.locator('table.data tbody tr').count()
    // "whole history" = alert status events + review / field_inspection / alert_dossier events for that alert
    const api = await (await (await apiAs('auditor')).get(`/audit?entity=alert&entity_id=${code}&limit=1000`)).json()
    expect(rows).toBe(api.total)
    const statusEv = Number(sql1(`SELECT count(*) FROM audit_event e JOIN alert al ON e.entity='alert' AND e.entity_id=al.alert_id::text WHERE al.alert_code='${code}'`))
    expect(rows).toBeGreaterThanOrEqual(statusEv)
    const actors = await page.locator('table.data tbody tr td:nth-child(3)').allTextContents()
    expect(actors.map((a) => a.split(' ')[0])).toEqual(api.items.map((e: { actor: string }) => e.actor))
    await page.screenshot({ path: shot('07-audit-alert-history') })
    // Reason codes / comments for transitions are NOT in the hash-chained audit row (only status before/after)
    const after = sql1(`SELECT e.after::text FROM audit_event e JOIN alert al ON e.entity='alert' AND e.entity_id=al.alert_id::text WHERE al.alert_code='${code}' AND e.action='STATUS' ORDER BY event_id DESC LIMIT 1`)
    test.info().annotations.push({ type: 'finding', description: `STATUS audit payload: ${after}` })
  })

  test('filter by actor; entity options include asset_source_link? (FINDING if missing)', async ({ page }) => {
    await uiLogin(page, 'admin')
    await page.goto('/#/audit')
    const opts = await page.locator('form.filterbar select').first().locator('option').allTextContents()
    const dbEntities = sql(`SELECT DISTINCT entity FROM audit_event ORDER BY 1`).map((r) => r[0])
    test.info().annotations.push({ type: 'finding', description: `UI entity options: ${opts.join(',')}; DB entities: ${dbEntities.join(',')}` })
    await expect(page.locator('table.data tbody tr').first()).toBeVisible()
    await page.getByLabel('Actor').fill('reviewer')
    const resp = page.waitForResponse((r) => r.url().includes('/api/audit?') && r.url().includes('actor=reviewer'))
    await page.getByRole('button', { name: 'Filter' }).click()
    await resp; await page.waitForTimeout(500)
    const actors = new Set((await page.locator('table.data tbody tr td:nth-child(3)').allTextContents()).map((a) => a.split(' ')[0]))
    expect([...actors].every((a) => a === 'reviewer')).toBe(true)
  })

  test('audit view pages through all events (minor 11 fixed)', async ({ page }) => {
    await uiLogin(page, 'auditor')
    await page.goto('/#/audit')
    await expect(page.locator('table.data tbody tr')).toHaveCount(200)
    const first = await page.locator('table.data tbody tr td').first().textContent()
    await page.getByRole('button', { name: 'Older' }).click()
    await expect(page.getByText(/showing 201–400/)).toBeVisible()
    expect(await page.locator('table.data tbody tr td').first().textContent()).not.toBe(first)
  })
})
