import { useEffect, useState } from 'react'
import { api, download, isAbort } from '../api'
import { go } from '../router'
import { fmtArea, fmtDateTime, human, lastFullMonth, recentMonths } from '../util'
import { RevertedTag, SeverityLabel, StatusBadge } from './Badges'

interface Report {
  month: string; district: string; generated_at: string; min_valid_fraction: number
  summary: { new_alerts: number; new_alerts_by_severity: Record<string, number>; new_alerts_reverted?: number; status_changes: number; status_changes_by_target: Record<string, number>; closed_cases: number; assets_without_usable_observation: number; coverage: { monitored_assets: number; with_usable_observation: number; coverage_fraction: number | null } }
  new_alerts: { alert_code: string; asset_code: string; asset_name: string | null; district: string | null; mandal: string | null; severity_label: string | null; area_m2: number | null; inside_m2?: number | null; zone: string | null; change_type: string | null; status: string; reverted?: boolean }[]
  status_changes: { alert_code: string; from_status: string; to_status: string; reason_code: string | null; actor: string; at: string }[]
  closed_cases: { alert_code: string; asset_code: string; actor: string; at: string }[]
  assets_without_usable_observation: { asset_code: string; asset_name: string | null; district: string | null; mandal: string | null; n_obs: number; best_valid_fraction: number | null }[]
}

export default function ReportsPage() {
  const [month, setMonth] = useState(lastFullMonth())
  const [district, setDistrict] = useState('')
  const [districts, setDistricts] = useState<{ code: string; name: string | null }[]>([])
  const [r, setR] = useState<Report | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [months, setMonths] = useState<string[]>(() => recentMonths(24))
  useEffect(() => { api.get<{ code: string; name: string | null }[]>('/stats/districts').then(setDistricts).catch(() => {}) }, [])
  // M3: months from the data range (first observation/alert month .. now), not a fixed 24-month window
  useEffect(() => { api.get<{ report_months: string[] }>('/stats/months').then((x) => { if (x.report_months.length) setMonths(x.report_months) }).catch(() => {}) }, [])
  // M1: switching month/district aborts the previous request, so an older, slower response cannot win
  useEffect(() => {
    const ac = new AbortController()
    setR(null); setErr(null)
    api.get<Report>('/reports/monthly', { month, district }, ac.signal).then(setR).catch((e) => { if (!isAbort(e)) setErr(e.message) })
    return () => ac.abort()
  }, [month, district])
  return (
    <div className="report">
      <div className="row between wrap">
        <h1>Monthly report</h1>
        <div className="row gap wrap">
          <label className="inline">Month<select value={month} onChange={(e) => setMonth(e.target.value)}>{(months.includes(month) ? months : [month, ...months]).map((m) => <option key={m}>{m}</option>)}</select></label>
          <label className="inline">District<select value={district} onChange={(e) => setDistrict(e.target.value)}><option value="">All (my jurisdiction)</option>{districts.map((d) => <option key={d.code} value={d.name ?? d.code}>{d.name ?? d.code}</option>)}</select></label>
          <button className="btn primary small" onClick={() => download(`/reports/monthly.pdf?month=${month}${district ? `&district=${encodeURIComponent(district)}` : ''}`, `llw_monthly_${month}.pdf`)}>Download PDF</button>
        </div>
      </div>
      <p className="legal-box tiny">Suspected changes from satellite screening — not legal determinations. Assets without a usable observation are listed explicitly and are <strong>not</strong> treated as "no change".</p>
      {err && <p className="error">{err}</p>}
      {!r && !err && <p className="muted">Loading…</p>}
      {r && (<>
        <div className="kpis">
          <div className="kpi card"><span className="kpi-label">New alerts</span><span className="kpi-value">{r.summary.new_alerts}</span><span className="kpi-sub">{Object.entries(r.summary.new_alerts_by_severity).map(([k, v]) => `${human(k)} ${v}`).join(' · ') || '—'}{r.summary.new_alerts_reverted ? ` · ${r.summary.new_alerts_reverted} reverted` : ''}</span></div>
          <div className="kpi card"><span className="kpi-label">Status changes</span><span className="kpi-value">{r.summary.status_changes}</span></div>
          <div className="kpi card"><span className="kpi-label">Closed cases</span><span className="kpi-value">{r.summary.closed_cases}</span></div>
          <div className="kpi card"><span className="kpi-label">Without usable observation</span><span className="kpi-value">{r.summary.assets_without_usable_observation}</span>
            <span className="kpi-sub">coverage {r.summary.coverage.coverage_fraction == null ? '—' : `${(r.summary.coverage.coverage_fraction * 100).toFixed(0)}%`} of {r.summary.coverage.monitored_assets}</span></div>
        </div>
        <section className="card"><h3>1. New alerts ({r.new_alerts.length})</h3>
          <div className="scroll-x"><table className="data"><thead><tr><th>Alert</th><th>Asset</th><th>District / mandal</th><th>Severity</th><th>Change</th><th>Inside / area</th><th>Zone</th><th>Status</th></tr></thead>
            <tbody>{r.new_alerts.map((a) => <tr key={a.alert_code} className="clickable" onClick={() => go('alert', a.alert_code)}><td className="mono">{a.alert_code}</td><td>{a.asset_name ?? a.asset_code}</td><td>{a.district} / {a.mandal}</td><td><SeverityLabel label={a.severity_label} /></td><td>{human(a.change_type)}</td><td>{a.inside_m2 != null ? `${fmtArea(a.inside_m2)} / ` : ''}{fmtArea(a.area_m2)}</td><td>{human(a.zone)}</td><td><StatusBadge status={a.status} />{a.reverted && <> <RevertedTag /></>}</td></tr>)}</tbody></table></div></section>
        <section className="card"><h3>2. Status changes ({r.status_changes.length})</h3>
          <div className="scroll-x"><table className="data tiny"><thead><tr><th>When</th><th>Alert</th><th>From → to</th><th>Reason</th><th>Actor</th></tr></thead>
            <tbody>{r.status_changes.map((c, i) => <tr key={`${c.alert_code}-${c.at}-${i}`}><td>{fmtDateTime(c.at)}</td><td className="mono">{c.alert_code}</td><td>{human(c.from_status)} → {human(c.to_status)}</td><td>{human(c.reason_code)}</td><td>{c.actor}</td></tr>)}</tbody></table></div></section>
        <section className="card"><h3>3. Closed cases ({r.closed_cases.length})</h3>
          <ul className="tiny">{r.closed_cases.map((c) => <li key={`${c.alert_code}-${c.at}`}>{c.alert_code} ({c.asset_code}) — closed by {c.actor} {fmtDateTime(c.at)}</li>)}</ul></section>
        <section className="card"><h3>4. Monitored assets without a usable observation ({r.assets_without_usable_observation.length})</h3>
          <div className="scroll-x"><table className="data tiny"><thead><tr><th>Asset</th><th>Name</th><th>District / mandal</th><th>Obs in month</th><th>Best valid fraction (≥ {r.min_valid_fraction} needed)</th></tr></thead>
            <tbody>{r.assets_without_usable_observation.map((a) => <tr key={a.asset_code} className="clickable" onClick={() => go('asset', a.asset_code)}><td className="mono">{a.asset_code}</td><td>{a.asset_name}</td><td>{a.district} / {a.mandal}</td><td>{a.n_obs}</td><td>{a.best_valid_fraction == null ? 'none' : a.best_valid_fraction.toFixed(2)}</td></tr>)}</tbody></table></div></section>
      </>)}
    </div>
  )
}
