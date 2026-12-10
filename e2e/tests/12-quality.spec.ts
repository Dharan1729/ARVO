import { test, expect } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { apiAs, shot, sql, uiLogin } from './helpers'

// Section 13: pick alerts across change types / cells / states, capture evidence as an officer would see it,
// and dump the facts needed to judge whether the evidence supports the alert.
test('result quality sample: 12 alerts across types, cells and candidate states', async ({ page }) => {
  test.setTimeout(300_000)
  const picks = sql(`
    (SELECT alert_code, 'top1' FROM alert ORDER BY CASE upper(severity_label) WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END, severity DESC, confidence DESC, alert_code LIMIT 3)
    UNION ALL (SELECT DISTINCT ON (change_type, candidate_state) alert_code, change_type||'/'||candidate_state FROM alert
               WHERE EXISTS (SELECT 1 FROM evidence_item e WHERE e.alert_id=alert.alert_id AND kind='CHIP_AFTER')
               ORDER BY change_type, candidate_state, severity DESC, alert_code)
    UNION ALL (SELECT alert_code, 'C04-cell' FROM alert WHERE cell_id='C04' ORDER BY severity DESC LIMIT 1)`)
  await uiLogin(page, 'officer')
  const c = await apiAs('officer')
  const facts: string[] = []
  for (const [code, why] of picks) {
    const p = await (await c.get(`/alerts/${code}`)).json()
    await page.goto(`/#/alert/${code}`)
    await expect(page.locator('.panel h2')).toBeVisible()
    await page.locator('.panel').getByRole('button', { name: 'Side by side' }).click()
    await page.waitForTimeout(1200)
    await page.locator('.panel .chips').screenshot({ path: shot(`13-${code}-rgb`) })
    await page.locator('.panel').getByRole('button', { name: 'Land-state classes' }).click()
    await page.waitForTimeout(800)
    await page.locator('.panel .chips').screenshot({ path: shot(`13-${code}-classes`) })
    await page.locator('.panel .metrics').screenshot({ path: shot(`13-${code}-metrics`) })
    const ev = Object.fromEntries(p.evidence.filter((e: { kind: string }) => e.kind.startsWith('CHIP')).map((e: { kind: string; obs_date: string }) => [e.kind, e.obs_date]))
    facts.push(JSON.stringify({ code, why, type: p.change_type, from: p.from_class, to: p.to_class, zone: p.zone, sev: p.severity_label, conf: p.confidence,
      area: p.area_m2, inside_gov: p.zone_areas_computed.inside_governing_m2, state: p.candidate_state, month: p.monitoring_month,
      first: p.persistence.first_seen, last: p.persistence.last_seen, sup: p.persistence.n_obs_supporting, con: p.persistence.n_obs_contradicting,
      before: ev.CHIP_BEFORE, after: ev.CHIP_AFTER, asset: p.asset.primary_name ?? p.asset.asset_code, summary: p.summary }))
  }
  fs.writeFileSync(path.join(__dirname, '..', 'artifacts', 'quality-sample.jsonl'), facts.join('\n') + '\n')
  test.info().annotations.push({ type: 'info', description: `${picks.length} alerts captured -> artifacts/quality-sample.jsonl` })
})
