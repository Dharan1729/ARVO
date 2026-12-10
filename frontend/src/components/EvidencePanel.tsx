import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, download, url, type AlertPackage, type Boundary, type TimeSeries, type User } from '../api'
import { fmtArea, fmtDate, fmtDateTime, fmtNum, human } from '../util'
import { RevertedTag, SeverityLabel, StatusBadge } from './Badges'
import ChipCompare from './ChipCompare'
import TimeSeriesChart from './TimeSeriesChart'
import TransitionDialog from './TransitionDialog'

export function BoundaryProvenance({ b, title }: { b: Boundary; title: string }) {
  const p = { ...b, ...(b.provenance ?? {}), ...(b.legal_instrument ?? {}) } as Record<string, unknown>
  const v = (k: string) => (p[k] == null ? null : String(p[k]))
  const inst = [v('instrument_kind'), v('instrument_reference'), v('issued_by'), v('issued_on')].filter(Boolean)
  return (
    <div className="prov">
      <div className="prov-title">{title}: <strong>{human(b.btype)}</strong> · legal status <strong>{human(b.legal_status)}</strong>
        {(b.is_derived || b.btype === 'BUFFER_DERIVED' || b.btype === 'OBSERVED_MAX_EXTENT') && <span className="tag warn">derived — not notified</span>}</div>
      <dl className="kv tiny">
        <dt>Source</dt><dd>{v('publisher') ?? '—'} [{v('source_id') ?? '—'}] record {v('native_id') ?? '—'}</dd>
        <dt>Authority</dt><dd>{v('authority_level') ?? '—'} · retrieved {fmtDate(v('retrieved_at'))}</dd>
        {inst.length > 0 && <><dt>Legal instrument</dt><dd>{inst.join(' · ')}</dd></>}
        {b.derivation_rule && <><dt>Derivation</dt><dd>{b.derivation_rule}</dd></>}
        <dt>Area · accuracy</dt><dd>{fmtArea(b.area_m2)} · ±{b.positional_accuracy_m ?? '?'} m{b.capture_method ? ` · ${b.capture_method}` : ''}</dd>
      </dl>
    </div>
  )
}

function InspectionForm({ code, centroid, onDone }: { code: string; centroid: { lon: number; lat: number }; onDone: (m: string) => void }) {
  const [lon, setLon] = useState(''); const [lat, setLat] = useState('')
  const [finding, setFinding] = useState(''); const [notes, setNotes] = useState('')
  const [files, setFiles] = useState<FileList | null>(null)
  const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false)
  const locate = () => navigator.geolocation?.getCurrentPosition(
    (p) => { setLon(p.coords.longitude.toFixed(6)); setLat(p.coords.latitude.toFixed(6)) },
    () => setErr('Location unavailable — enter coordinates'), { enableHighAccuracy: true })
  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null)
    const f = new FormData()
    f.set('lon', lon); f.set('lat', lat); if (finding) f.set('finding', finding); if (notes) f.set('notes', notes)
    f.set('visited_at', new Date().toISOString())
    Array.from(files ?? []).forEach((x) => f.append('photos', x))
    try {
      const r = await api.postForm<{ photos: unknown[]; warning: string | null }>(`/alerts/${encodeURIComponent(code)}/inspection`, f)
      onDone(`Inspection saved with ${r.photos.length} photo(s)${r.warning ? ` — ⚠ ${r.warning}` : ''}`)
    } catch (ex) { setErr((ex as Error).message) } finally { setBusy(false) }
  }
  return (
    <form className="subform" onSubmit={submit}>
      <div className="row gap wrap">
        <label className="inline">Lon<input value={lon} onChange={(e) => setLon(e.target.value)} required size={10} inputMode="decimal" /></label>
        <label className="inline">Lat<input value={lat} onChange={(e) => setLat(e.target.value)} required size={10} inputMode="decimal" /></label>
        <button type="button" className="btn small" onClick={locate}>Use my location</button>
        <button type="button" className="btn small ghost" onClick={() => { setLon(centroid.lon.toFixed(6)); setLat(centroid.lat.toFixed(6)) }}>Alert centroid</button>
      </div>
      <label>Finding<select value={finding} onChange={(e) => setFinding(e.target.value)}>
        <option value="">—</option>{['STRUCTURE_PRESENT', 'EARTH_FILL_PRESENT', 'NO_CHANGE_ON_GROUND', 'SEASONAL_AGRICULTURE', 'AUTHORISED_WORK', 'ACCESS_DENIED'].map((x) => <option key={x} value={x}>{human(x)}</option>)}
      </select></label>
      <label>Notes<textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></label>
      <label>Geotagged photos<input type="file" accept="image/jpeg,image/png,image/webp" multiple capture="environment" onChange={(e) => setFiles(e.target.files)} /></label>
      {err && <div className="error">{err}</div>}
      <button className="btn primary small" disabled={busy}>{busy ? 'Uploading…' : 'Save inspection'}</button>
      <p className="tiny muted">JPEG, PNG or WebP, up to 12 photos. Each photo is checked and re-encoded (the original's SHA-256 is kept in its metadata); capture points &gt; 100 m from the alert are flagged.</p>
    </form>
  )
}

function ReviewForm({ code, onDone }: { code: string; onDone: (m: string) => void }) {
  const [real, setReal] = useState(''); const [stage, setStage] = useState('DESK'); const [decision, setDecision] = useState(''); const [comment, setComment] = useState('')
  const [err, setErr] = useState<string | null>(null)
  async function submit(e: FormEvent) {
    e.preventDefault()
    try {
      await api.post(`/alerts/${encodeURIComponent(code)}/review`, { stage, is_real_change: real === '' ? null : real === 'yes', decision: decision || null, comment: comment || null })
      onDone('Review recorded')
    } catch (ex) { setErr((ex as Error).message) }
  }
  return (
    <form className="subform" onSubmit={submit}>
      <div className="row gap wrap">
        <label className="inline">Stage<select value={stage} onChange={(e) => setStage(e.target.value)}>{['DESK', 'HIRES', 'FIELD', 'FINAL'].map((s) => <option key={s}>{s}</option>)}</select></label>
        <label className="inline">Real physical change?<select value={real} onChange={(e) => setReal(e.target.value)}><option value="">unsure</option><option value="yes">yes</option><option value="no">no</option></select></label>
      </div>
      <label>Decision<input value={decision} onChange={(e) => setDecision(e.target.value)} placeholder="e.g. CONFIRMED / FALSE_POSITIVE" maxLength={60} /></label>
      <label>Comment<textarea rows={2} value={comment} onChange={(e) => setComment(e.target.value)} /></label>
      {err && <div className="error">{err}</div>}
      <button className="btn small primary">Save review</button>
    </form>
  )
}

/** QA M4: the chart window always reaches back 6 months before first_seen (min 24, max 120 months). */
export function chartMonths(firstSeen: string | null | undefined): number {
  if (!firstSeen) return 24
  const f = new Date(`${firstSeen.slice(0, 7)}-01T00:00:00`), now = new Date()
  const n = (now.getFullYear() - f.getFullYear()) * 12 + (now.getMonth() - f.getMonth()) + 1 + 6
  return Math.max(24, Math.min(120, n))
}

export default function EvidencePanel({ code, user, onClose, onChanged }: { code: string; user: User; onClose: () => void; onChanged: () => void }) {
  const [pkg, setPkg] = useState<AlertPackage | null>(null)
  const [ts, setTs] = useState<TimeSeries | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [dialog, setDialog] = useState<{ to: string; reason: boolean; label: string } | null>(null)
  const [form, setForm] = useState<'review' | 'inspection' | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const load = useCallback(() => {
    api.get<AlertPackage>(`/alerts/${encodeURIComponent(code)}`).then((p) => {
      setPkg(p)
      api.get<TimeSeries>(`/assets/${encodeURIComponent(p.asset.asset_code)}/timeseries`, { months: chartMonths(p.persistence.first_seen) }).then(setTs).catch(() => setTs(null))
    }).catch((e) => setErr(e.message))
  }, [code])
  useEffect(load, [load])
  const done = (m: string) => { setDialog(null); setForm(null); setMsg(m); load(); onChanged() }

  if (err) return <aside className="panel"><button className="btn small ghost close" onClick={onClose}>✕</button><div className="error pad">{err}</div></aside>
  if (!pkg) return <aside className="panel"><div className="pad muted">Loading evidence…</div></aside>
  const za = pkg.zone_areas_computed
  const canReview = user.roles.some((r) => ['ADMIN', 'REVIEWER', 'GIS_ANALYST', 'MONITORING_OFFICER'].includes(r))
  const canInspect = user.roles.some((r) => ['ADMIN', 'FIELD_INSPECTOR', 'MONITORING_OFFICER'].includes(r))
  const timeline = [
    ...pkg.transitions.map((t) => ({ at: t.at, kind: 'transition', text: `${human(t.from_status)} → ${human(t.to_status)}`, who: t.actor, extra: [t.reason_code && `reason ${human(t.reason_code)}`, t.comment].filter(Boolean).join(' · ') })),
    ...pkg.reviews.map((r) => ({ at: r.at, kind: 'review', text: `Review (${r.stage})${r.decision ? `: ${r.decision}` : ''}`, who: r.reviewer, extra: [r.is_real_change == null ? '' : r.is_real_change ? 'real change' : 'not a real change', r.comment].filter(Boolean).join(' · ') })),
    ...pkg.inspections.map((i) => ({ at: i.visited_at, kind: 'inspection', text: `Field inspection${i.finding ? `: ${human(i.finding)}` : ''}`, who: i.inspector, extra: `${i.photos.length} photo(s)${i.photos.some((p) => (p.meta as Record<string, unknown>)?.far_from_alert) ? ' · ⚠ captured > 100 m from alert' : ''}${i.notes ? ` · ${i.notes}` : ''}` })),
  ].sort((a, b) => a.at.localeCompare(b.at))

  return (
    <aside className="panel" aria-label={`Evidence for alert ${pkg.alert_code}`}>
      <header className="panel-head">
        <div>
          <h2>{pkg.asset.primary_name ?? pkg.asset.asset_code}</h2>
          <div className="row gap wrap"><span className="mono">{pkg.alert_code}</span><SeverityLabel label={pkg.severity_label} /><StatusBadge status={pkg.status} />
            {pkg.provisional && <span className="tag">provisional</span>}{pkg.reverted && <RevertedTag long />}</div>
          <div className="tiny muted"><a href={`#/asset/${encodeURIComponent(pkg.asset.asset_code)}`}>{pkg.asset.asset_code}</a> · {human(pkg.asset.kind)} · {pkg.asset.district_name} / {pkg.asset.mandal_name} · {pkg.asset.village_name}</div>
        </div>
        <button className="btn small ghost" onClick={onClose} aria-label="Close evidence panel">✕</button>
      </header>
      <div className="legal-box" role="note"><strong>Suspected change — not a legal determination.</strong> {pkg.disclaimer}</div>
      {pkg.reverted && <div className="reverted-box" role="note"><strong>Reverted.</strong> The latest satellite observations no longer show
        this change (change-engine state TRANSIENT): it is likely a false or temporary detection. The case status is unchanged
        until an officer closes it, e.g. dismiss with a reason.</div>}
      {msg && <div className="toast" role="status" onClick={() => setMsg(null)}>{msg}</div>}

      <section className="actions">
        {pkg.allowed_transitions.map((t) => (
          <button key={t.to} className={`btn small ${t.to === 'DISMISSED' ? 'danger' : 'primary'}`} onClick={() => setDialog({ to: t.to, reason: t.requires_reason, label: t.label })}>{t.label}</button>
        ))}
        {canReview && <button className="btn small" onClick={() => setForm(form === 'review' ? null : 'review')}>Record review</button>}
        {canInspect && <button className="btn small" onClick={() => setForm(form === 'inspection' ? null : 'inspection')}>Field inspection</button>}
        <button className="btn small" onClick={() => download(`/alerts/${encodeURIComponent(pkg.alert_code)}/dossier.pdf`, `${pkg.alert_code}_dossier.pdf`).then((v) => setMsg(`Dossier downloaded · verification code ${v}`)).catch((e) => setMsg(e.message))}>Download dossier PDF</button>
      </section>
      {form === 'review' && <ReviewForm code={pkg.alert_code} onDone={done} />}
      {form === 'inspection' && <InspectionForm code={pkg.alert_code} centroid={pkg.centroid} onDone={done} />}

      <section><h3>Before / after</h3><ChipCompare assetCode={pkg.asset.asset_code} alertCode={pkg.alert_code} evidence={pkg.evidence} /></section>

      <section>
        <h3>Change metrics</h3>
        <dl className="metrics">
          <div><dt>Change</dt><dd>{human(pkg.change_type)}</dd></div>
          <div><dt>Inside governing boundary</dt><dd><strong>{fmtArea(pkg.inside_m2 ?? za.inside_governing_m2)}</strong>{pkg.area_m2 && (pkg.inside_m2 ?? za.inside_governing_m2) != null
            ? <span className="muted"> ({Math.round(100 * ((pkg.inside_m2 ?? za.inside_governing_m2) as number) / pkg.area_m2)}%)</span> : null}</dd></div>
          <div><dt>Total change area</dt><dd>{fmtArea(pkg.area_m2)}{pkg.current_area_m2 != null && pkg.area_m2 != null && pkg.current_area_m2 < 0.8 * pkg.area_m2
            ? <span className="muted"> (latest {fmtArea(pkg.current_area_m2)})</span> : null}</dd></div>
          <div><dt>Mostly in</dt><dd>{human(pkg.zone)}</dd></div>
          <div><dt>Confidence</dt><dd>{fmtNum(pkg.confidence)}</dd></div>
          <div><dt>Severity score</dt><dd>{fmtNum(pkg.severity)}</dd></div>
          <div><dt>First seen</dt><dd>{fmtDate(pkg.persistence.first_seen)}</dd></div>
          <div><dt>Persistence</dt><dd>{pkg.persistence.n_obs_supporting ?? '—'} obs support · {pkg.persistence.n_obs_contradicting ?? 0} contradict</dd></div>
          <div><dt>Monitoring month</dt><dd>{pkg.monitoring_month}</dd></div>
          <div><dt>Inside buffer</dt><dd>{fmtArea(za.inside_buffer_m2)}</dd></div>
          <div><dt>Adjacent ≤ 100 m</dt><dd>{fmtArea(za.adjacent_100m_m2)}</dd></div>
          <div><dt>Assignee / due</dt><dd>{pkg.assignee ?? '—'}{pkg.due_at ? ` · ${fmtDate(pkg.due_at)}` : ''}</dd></div>
        </dl>
        {pkg.summary && <p className="tiny">{pkg.summary}</p>}
        {pkg.persistence.supporting_obs.length > 0 && <p className="tiny muted">Supporting observations: {pkg.persistence.supporting_obs.join(', ')}</p>}
      </section>

      <section>{ts ? <TimeSeriesChart ts={ts} firstSeen={pkg.persistence.first_seen} /> : <p className="muted tiny">No time series.</p>}</section>

      <section>
        <h3>Governing geometry &amp; provenance</h3>
        {pkg.governing_boundary && <BoundaryProvenance b={pkg.governing_boundary} title="Governing" />}
        {pkg.buffer_boundary && <BoundaryProvenance b={pkg.buffer_boundary} title="Buffer" />}
        {pkg.asset.governing_reason && <p className="tiny">Why this boundary governs: {pkg.asset.governing_reason}</p>}
        <p className="tiny">Identifiers: {pkg.asset.identifiers.map((i) => `${i.scheme} ${i.value}`).join(' · ') || '—'}</p>
        <h4>Processing provenance</h4>
        <table className="data tiny"><thead><tr><th>Run</th><th>Kind</th><th>Code</th><th>Model</th><th>Params hash</th></tr></thead>
          <tbody>{pkg.provenance.runs.map((r) => <tr key={r.run_id}><td className="mono">{r.run_id?.slice(0, 8)}</td><td>{r.kind}</td><td>{r.code_version}</td><td>{r.model_name ?? '—'}</td><td className="mono">{r.params_sha256?.slice(0, 12)}</td></tr>)}</tbody></table>
        {(pkg.provenance.models ?? []).length > 0 && (
          <p className="tiny">Segmentation model: {pkg.provenance.models!.map((m) => `${m.name} (${m.architecture ?? m.task}, sha256 ${(m.artifact_sha256 ?? '—').slice(0, 12)}, ${m.n_products} land-state products used, ${m.approved_by ? `approved by ${m.approved_by}` : 'not yet approved'})`).join('; ')}</p>
        )}
        <details className="tiny"><summary>Evidence register ({pkg.evidence.length})</summary>
          <ul>{pkg.evidence.map((e) => <li key={e.evidence_id}>{human(e.kind)} {e.obs_date} {e.url && <a href={url(e.url)} target="_blank" rel="noreferrer">open</a>} <span className="mono">sha256 {e.sha256.slice(0, 16)}…</span></li>)}</ul>
        </details>
      </section>

      <section>
        <h3>Lifecycle</h3>
        <ol className="timeline">
          <li><span className="t-when">{fmtDateTime(pkg.created_at)}</span><span className="t-what">Alert created by pipeline</span></li>
          {timeline.map((t, i) => <li key={i} className={`t-${t.kind}`}><span className="t-when">{fmtDateTime(t.at)}</span><span className="t-what">{t.text} <span className="muted">by {t.who}</span>{t.extra && <div className="tiny muted">{t.extra}</div>}</span></li>)}
        </ol>
        {pkg.inspections.some((i) => i.photos.length) && (
          <div className="photos">{pkg.inspections.flatMap((i) => i.photos).map((p) => p.url && <a key={p.evidence_id} href={url(p.url)} target="_blank" rel="noreferrer"><img src={url(p.url)} alt="Field photo" loading="lazy" /></a>)}</div>
        )}
      </section>
      {dialog && <TransitionDialog codes={[pkg.alert_code]} toStatus={dialog.to} requiresReason={dialog.reason} label={dialog.label} onClose={() => setDialog(null)} onDone={done} />}
    </aside>
  )
}
