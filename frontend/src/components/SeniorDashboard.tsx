import { useEffect, useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { human } from '../util'
import BarList from './BarList'

interface Overview {
  generated_at: string; scope: string | string[]
  alerts: {
    total: number; open: number; overdue: number; latest_monitoring_month: string | null
    by_status: { status: string; n: number }[]; by_severity: { severity: string; n: number; open: number }[]
    by_district: { district: string; total: number; open: number; open_high: number; actionable: number; dismissed: number }[]
    ageing_open: { bucket: string; n: number }[]; dismissal_reasons: { reason_code: string | null; n: number }[]
  }
  assets: { total: number; monitored: number; with_open_alerts: number; governed_area_ha: number | null }
  coverage: Record<'last_month' | 'current_month', { month: string; monitored_assets: number; with_usable_observation: number; without_usable_observation: number; coverage_fraction: number | null }>
}

function Kpi({ label, value, sub, onClick }: { label: string; value: string | number; sub?: string; onClick?: () => void }) {
  return (
    <button className="kpi card" onClick={onClick} disabled={!onClick}>
      <span className="kpi-label">{label}</span><span className="kpi-value">{value}</span>{sub && <span className="kpi-sub">{sub}</span>}
    </button>
  )
}

export default function SeniorDashboard() {
  const [o, setO] = useState<Overview | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => { api.get<Overview>('/stats/overview').then(setO).catch((e) => setErr(e.message)) }, [])
  if (err) return <p className="error pad">{err}</p>
  if (!o) return <p className="pad muted">Loading…</p>
  const high = o.alerts.by_severity.find((s) => s.severity === 'HIGH')?.open ?? 0
  const cov = o.coverage.last_month
  const toQueue = (patch: Record<string, string>) => {
    sessionStorage.setItem('llw.filters', JSON.stringify({ district: '', mandal: '', status: 'OPEN', severity: '', month: '', q: '', ...patch }))
    go('queue')
  }
  return (
    <div className="dashboard">
      <div className="row between wrap"><h1>Overview</h1>
        <span className="tiny muted">Scope: {Array.isArray(o.scope) ? o.scope.join(', ') : o.scope} · latest monitoring month {o.alerts.latest_monitoring_month ?? '—'} · generated {new Date(o.generated_at).toLocaleString('en-IN')}</span></div>
      <div className="kpis">
        <Kpi label="Open alerts" value={o.alerts.open} sub={`${o.alerts.total} total`} onClick={() => toQueue({})} />
        <Kpi label="Open — high severity" value={high} onClick={() => toQueue({ severity: 'HIGH' })} />
        <Kpi label="Overdue (past SLA)" value={o.alerts.overdue} />
        <Kpi label="Monitored assets" value={o.assets.monitored} sub={`${o.assets.with_open_alerts} with open alerts`} />
        <Kpi label={`Coverage ${cov.month}`} value={cov.coverage_fraction == null ? '—' : `${(cov.coverage_fraction * 100).toFixed(0)}%`}
          sub={`${cov.without_usable_observation} assets without usable observation`} />
        <Kpi label="Governed area" value={o.assets.governed_area_ha == null ? '—' : `${o.assets.governed_area_ha.toLocaleString('en-IN')} ha`} sub="governing boundaries" />
      </div>
      <div className="dash-grid">
        <section className="card"><h3>Open alerts by district</h3>
          <BarList rows={o.alerts.by_district.map((d) => ({ label: d.district, value: d.open }))}
            detail={(l) => { const d = o.alerts.by_district.find((x) => x.district === l)!; return `${d.open} open (${d.open_high} high) · ${d.total} total · ${d.actionable} actionable · ${d.dismissed} dismissed` }} />
        </section>
        <section className="card"><h3>Ageing of open alerts (days since detection)</h3>
          <BarList rows={o.alerts.ageing_open.map((a) => ({ label: `${a.bucket} days`, value: a.n }))} color="#6250d6" />
        </section>
        <section className="card"><h3>Alerts by status</h3>
          <BarList rows={o.alerts.by_status.map((s) => ({ label: human(s.status), value: s.n }))} color="#1baf7a" />
        </section>
        <section className="card"><h3>Dismissal reasons (model QA signal)</h3>
          <BarList rows={o.alerts.dismissal_reasons.map((d) => ({ label: human(d.reason_code ?? 'unspecified'), value: d.n }))} color="#eb6834" />
        </section>
        <section className="card"><h3>District scorecard</h3>
          <div className="scroll-x"><table className="data"><thead><tr><th>District</th><th>Total</th><th>Open</th><th>Open high</th><th>Actionable</th><th>Dismissed</th></tr></thead>
            <tbody>{o.alerts.by_district.map((d) => <tr key={d.district} className="clickable" onClick={() => toQueue({ district: d.district })}><td>{d.district}</td><td>{d.total}</td><td>{d.open}</td><td>{d.open_high}</td><td>{d.actionable}</td><td>{d.dismissed}</td></tr>)}</tbody></table></div>
        </section>
      </div>
    </div>
  )
}
