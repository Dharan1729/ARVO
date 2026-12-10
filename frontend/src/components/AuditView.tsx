import { useEffect, useState } from 'react'
import { api } from '../api'
import { fmtDateTime } from '../util'

interface Ev { event_id: number; at: string; actor: string; actor_kind: string | null; entity: string; entity_id: string; action: string; before: unknown; after: unknown; client_ip: string | null; prev_hash: string; hash: string; alert_code: string | null }
interface Verify { ok: boolean; events: number; walked_from_genesis: number; hash_mismatch_event_ids: number[]; dangling_prev_hash_event_ids: number[]; forked_at_event_ids: number[]; head_hash: string | null; checked_at: string; note: string }

export default function AuditView() {
  const [entity, setEntity] = useState('')
  const [entityId, setEntityId] = useState('')
  const [actor, setActor] = useState('')
  const [data, setData] = useState<{ total: number; items: Ev[] } | null>(null)
  const [v, setV] = useState<Verify | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const load = () => api.get<{ total: number; items: Ev[] }>('/audit', { entity, entity_id: entityId, actor, limit: 300 }).then(setData).catch((e) => setErr(e.message))
  useEffect(() => { load() }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const verify = () => { setBusy(true); api.get<Verify>('/audit/verify').then(setV).catch((e) => setErr(e.message)).finally(() => setBusy(false)) }
  const j = (x: unknown) => (x == null ? '' : JSON.stringify(x))
  return (
    <div className="audit">
      <div className="row between wrap"><h1>Audit trail</h1>
        <button className="btn primary" onClick={verify} disabled={busy}>{busy ? 'Verifying…' : 'Verify hash-chain integrity'}</button></div>
      {v && (
        <div className={`verify card ${v.ok ? 'ok' : 'bad'}`} role="status">
          <strong>{v.ok ? '✔ Chain intact' : '✖ Integrity problem detected'}</strong> — {v.events} events, {v.walked_from_genesis} linked from genesis · checked {fmtDateTime(v.checked_at)}
          {!v.ok && <div className="tiny">Hash mismatch: {v.hash_mismatch_event_ids.join(', ') || 'none'} · dangling: {v.dangling_prev_hash_event_ids.join(', ') || 'none'} · forks: {v.forked_at_event_ids.join(', ') || 'none'}</div>}
          <div className="tiny mono">head {v.head_hash}</div><div className="tiny muted">{v.note}</div>
        </div>
      )}
      <form className="row gap wrap filterbar" onSubmit={(e) => { e.preventDefault(); load() }}>
        <label>Entity<select value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">all</option>{['alert', 'review', 'field_inspection', 'alert_dossier', 'app_user'].map((x) => <option key={x}>{x}</option>)}</select></label>
        <label>Entity id / alert code<input value={entityId} onChange={(e) => setEntityId(e.target.value)} /></label>
        <label>Actor<input value={actor} onChange={(e) => setActor(e.target.value)} /></label>
        <button className="btn small">Filter</button>
      </form>
      {err && <p className="error">{err}</p>}
      {data && <p className="tiny muted">{data.total} events (newest first, showing {data.items.length})</p>}
      <div className="scroll-x"><table className="data tiny">
        <thead><tr><th>#</th><th>When</th><th>Actor</th><th>Entity</th><th>Action</th><th>Before → after</th><th>IP</th><th>Hash</th></tr></thead>
        <tbody>{data?.items.map((e) => (
          <tr key={e.event_id}><td>{e.event_id}</td><td>{fmtDateTime(e.at)}</td><td>{e.actor} <span className="muted">{e.actor_kind}</span></td>
            <td>{e.entity} <span className="mono">{e.alert_code ?? e.entity_id?.slice(0, 18)}</span></td><td>{e.action}</td>
            <td className="mono wrapcell">{j(e.before)}{e.before ? ' → ' : ''}{j(e.after)}</td><td>{e.client_ip ?? '—'}</td>
            <td className="mono" title={`prev ${e.prev_hash}`}>{e.hash.slice(0, 12)}…</td></tr>))}</tbody>
      </table></div>
    </div>
  )
}
