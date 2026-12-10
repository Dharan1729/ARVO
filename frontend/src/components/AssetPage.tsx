import { Fragment, useEffect, useMemo, useState } from 'react'
import { api, type Boundary, type TimeSeries, type User } from '../api'
import { DecisionButtons, MatchDetail, canReviewLinks } from './LinkReview'
import { go } from '../router'
import { fmtArea, fmtDate, human } from '../util'
import { RevertedTag, SeverityLabel, StatusBadge } from './Badges'
import { BoundaryProvenance } from './EvidencePanel'
import MapView from './MapView'
import TimeSeriesChart from './TimeSeriesChart'

interface AssetDetail {
  asset_code: string; kind: string; primary_name: string | null; name_te: string | null; monitoring_state: string
  priority: number; cell_id: string | null; admin: Record<string, string | null>; governing_reason: string | null
  reference_status: { values: Record<string, string> | null; note: string }
  boundaries: Boundary[]; identifiers: { scheme: string; value: string; source_id: string | null }[]
  source_links: { source_record_id: number; source_id: string; native_id: string; publisher: string; match_method: string | null; match_score: number | null; iou: number | null; decision: string; decided_by: string | null; match_detail: Record<string, unknown> | null }[]
  alerts: { alert_code: string; status: string; severity_label: string | null; area_m2: number | null; change_type: string | null; monitoring_month: string; first_seen: string | null; reverted?: boolean }[]
  observation_summary: { n_obs: number; n_usable: number; first_obs: string | null; last_usable: string | null }
}

export default function AssetPage({ code, user }: { code: string; user: User }) {
  const [v, setV] = useState(0)
  const [msg, setMsg] = useState<string | null>(null)
  const [a, setA] = useState<AssetDetail | null>(null)
  const [ts, setTs] = useState<TimeSeries | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [showOld, setShowOld] = useState(false)
  useEffect(() => {
    setA(null)
    api.get<AssetDetail>(`/assets/${encodeURIComponent(code)}`, { include_superseded: showOld }).then(setA).catch((e) => setErr(e.message))
    api.get<TimeSeries>(`/assets/${encodeURIComponent(code)}/timeseries`, { months: 24 }).then(setTs).catch(() => {})
  }, [code, showOld, v])
  const fc = useMemo<GeoJSON.FeatureCollection | null>(() => a && {
    type: 'FeatureCollection',
    features: a.boundaries.filter((b) => b.current !== false).map((b) => ({ type: 'Feature', geometry: b.geometry as GeoJSON.Geometry,
      properties: { asset_code: a.asset_code, primary_name: a.primary_name, btype: b.btype, lstatus: b.legal_status, is_governing: !!b.is_governing } })),
  }, [a])
  const gov = a?.boundaries.find((b) => b.is_governing)
  if (err) return <p className="error pad">{err}</p>
  if (!a) return <p className="pad muted">Loading…</p>
  return (
    <div className="asset-page">
      <div className="asset-head">
        <button className="btn small ghost" onClick={() => history.back()}>← Back</button>
        <h1>{a.primary_name ?? a.asset_code} {a.name_te && <span className="muted te" lang="te">{a.name_te}</span>}</h1>
        <div className="row gap wrap tiny"><span className="mono">{a.asset_code}</span><span className="tag">{human(a.kind)}</span>
          <span className="tag">{human(a.monitoring_state)}</span><span>Priority {a.priority}</span>
          <span>{a.admin.district_name} / {a.admin.mandal_name} / {a.admin.village_name ?? '—'}</span>{a.cell_id && <span>cell {a.cell_id}</span>}</div>
      </div>
      <div className="asset-grid">
        <div className="asset-map card"><MapView alerts={null} onSelect={(c) => go('alert', c)} boundaries={fc} focus={gov?.geometry as GeoJSON.Geometry} compact /></div>
        <div className="card">
          <h3>Reference status</h3>
          <div className="ref-status" role="note"><strong>{a.reference_status.note}</strong>
            {a.reference_status.values ? (
              <dl className="kv tiny">{Object.entries(a.reference_status.values).filter(([k]) => k !== 'source').map(([k, v]) => <Fragment key={k}><dt>{k.replace('WBS_', 'TGRAC ')}</dt><dd>{String(v)}</dd></Fragment>)}</dl>
            ) : <p className="tiny muted">No TGRAC reference status recorded.</p>}
          </div>
          <h3>Identifiers</h3>
          <table className="data tiny"><thead><tr><th>Scheme</th><th>Value</th><th>Source</th></tr></thead>
            <tbody>{a.identifiers.map((i) => <tr key={i.scheme + i.value}><td>{i.scheme}</td><td className="mono">{i.value}</td><td>{i.source_id ?? '—'}</td></tr>)}</tbody></table>
          <h3>Observations</h3>
          <p className="tiny">{a.observation_summary.n_obs} observations ({a.observation_summary.n_usable} usable) since {fmtDate(a.observation_summary.first_obs)} · last usable {fmtDate(a.observation_summary.last_usable)}</p>
        </div>
      </div>
      <section className="card">
        <div className="row between"><h3>Boundaries ({a.boundaries.length})</h3>
          <label className="inline tiny"><input type="checkbox" checked={showOld} onChange={(e) => setShowOld(e.target.checked)} /> include superseded versions</label></div>
        {a.governing_reason && <p className="tiny">Governing boundary rationale: {a.governing_reason}</p>}
        <div className="prov-grid">{a.boundaries.map((b) => (
          <div key={b.boundary_id} className={`prov-card ${b.is_governing ? 'gov' : ''}`}>
            <BoundaryProvenance b={b} title={b.is_governing ? 'GOVERNING' : `#${b.boundary_id}`} />
            {b.valid_to && <span className="tag">superseded {fmtDate(b.valid_to)}</span>}
          </div>))}</div>
      </section>
      <section className="card">{ts ? <TimeSeriesChart ts={ts} /> : <p className="muted tiny">No observations yet.</p>}</section>
      <section className="card">
        <h3>Alert history</h3>
        {a.alerts.length ? <table className="data"><thead><tr><th>Alert</th><th>Month</th><th>Severity</th><th>Change</th><th>Area</th><th>Status</th></tr></thead>
          <tbody>{a.alerts.map((x) => <tr key={x.alert_code} className="clickable" onClick={() => go('alert', x.alert_code)}><td className="mono">{x.alert_code}</td><td>{x.monitoring_month.slice(0, 7)}</td><td><SeverityLabel label={x.severity_label} /></td><td>{human(x.change_type)}</td><td>{fmtArea(x.area_m2)}</td><td><StatusBadge status={x.status} />{x.reverted && <> <RevertedTag /></>}</td></tr>)}</tbody></table>
          : <p className="tiny muted">No alerts for this asset.</p>}
      </section>
      <section className="card">
        <h3>Source links (reconciliation)</h3>
        {msg && <div className="toast" onClick={() => setMsg(null)}>{msg}</div>}
        <div className="scroll-x"><table className="data tiny"><thead><tr><th>Source</th><th>Record</th><th>Method</th><th>Score</th><th>Score components</th><th>Decision</th><th>By</th><th></th></tr></thead>
          <tbody>{a.source_links.map((l) => <tr key={l.source_id + l.native_id}><td>{l.publisher} [{l.source_id}]</td><td className="mono">{l.native_id}</td><td>{l.match_method ?? '—'}</td><td>{l.match_score ?? '—'}</td>
            <td><MatchDetail d={l.match_detail} /></td><td>{l.decision}</td><td>{l.decided_by ?? '—'}</td>
            <td>{l.decision === 'PROPOSED' && canReviewLinks(user) && <DecisionButtons assetCode={a.asset_code} sourceRecordId={l.source_record_id} onDone={(m) => { setMsg(m); setV((x) => x + 1) }} />}</td></tr>)}</tbody></table></div>
      </section>
    </div>
  )
}
