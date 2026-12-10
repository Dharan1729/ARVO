import { useEffect, useState } from 'react'
import { api, type User } from '../api'
import { go } from '../router'

export const canReviewLinks = (u: User) => u.roles.includes('ADMIN') || u.roles.includes('GIS_ANALYST')

/** Compact rendering of the registry's match_detail (score components). */
export function MatchDetail({ d }: { d: Record<string, unknown> | null | undefined }) {
  if (!d) return <span className="muted">—</span>
  const fmt = (v: unknown) => (typeof v === 'number' ? (Math.abs(v) >= 100 ? Math.round(v).toLocaleString('en-IN') : v.toFixed(2)) : typeof v === 'object' ? JSON.stringify(v) : String(v))
  return <span className="match-detail">{Object.entries(d).filter(([k]) => k !== 'weights').map(([k, v]) => <span key={k}><b>{k.replace(/_/g, ' ')}</b> {fmt(v)}</span>)}
    {d.weights ? <span className="muted" title={JSON.stringify(d.weights)}>weights…</span> : null}</span>
}

export function DecisionButtons({ assetCode, sourceRecordId, onDone }: { assetCode: string; sourceRecordId: number; onDone: (msg: string) => void }) {
  const [busy, setBusy] = useState(false)
  const decide = async (decision: 'ACCEPTED' | 'REJECTED') => {
    const comment = window.prompt(`${decision === 'ACCEPTED' ? 'Accept' : 'Reject'} this match — optional comment:`) ?? undefined
    if (comment === undefined) return
    setBusy(true)
    try {
      await api.post(`/assets/${encodeURIComponent(assetCode)}/source-links/${sourceRecordId}/decision`, { decision, comment: comment || null })
      onDone(`${assetCode}: link ${sourceRecordId} ${decision.toLowerCase()}`)
    } catch (e) { onDone((e as Error).message) } finally { setBusy(false) }
  }
  return <span className="row gap"><button className="btn tiny" disabled={busy} onClick={() => decide('ACCEPTED')}>Accept</button>
    <button className="btn tiny danger" disabled={busy} onClick={() => decide('REJECTED')}>Reject</button></span>
}

interface Link { asset_code: string; primary_name: string | null; district_name: string | null; source_record_id: number; native_id: string; source_id: string; match_method: string | null; match_score: number | null; iou: number | null; decision: string; match_detail: Record<string, unknown> | null }

/** Reconciliation queue: PROPOSED registry matches awaiting analyst decision (journey J1). */
export default function ReviewQueue({ user }: { user: User }) {
  const [data, setData] = useState<{ total: number; items: Link[] } | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [v, setV] = useState(0)
  useEffect(() => { api.get<{ total: number; items: Link[] }>('/source-links', { decision: 'PROPOSED', limit: 200 }).then(setData).catch((e) => setMsg(e.message)) }, [v])
  return (
    <div>
      <h1>Registry match review</h1>
      <p className="tiny muted">Proposed matches between source records and canonical assets (TGRAC / BaseLayers / SoI / Jal Dharohar / HMDA). Accepting a match lets the registry attach that source's identifiers on its next run. Every decision is audited.</p>
      {msg && <div className="toast" onClick={() => setMsg(null)}>{msg}</div>}
      {!data ? <p className="muted">Loading…</p> : <>
        <p className="tiny">{data.total} proposed (showing {data.items.length}, highest score first)</p>
        <div className="scroll-x"><table className="data tiny"><thead><tr><th>Asset</th><th>District</th><th>Source record</th><th>Method</th><th>Score</th><th>Score components</th><th></th></tr></thead>
          <tbody>{data.items.map((l) => <tr key={l.asset_code + l.source_record_id}>
            <td><a href={`#/asset/${encodeURIComponent(l.asset_code)}`} onClick={(e) => { e.preventDefault(); go('asset', l.asset_code) }}>{l.asset_code}</a> {l.primary_name}</td>
            <td>{l.district_name}</td><td>{l.source_id} <span className="mono">{l.native_id}</span></td><td>{l.match_method}</td>
            <td>{l.match_score?.toFixed(2) ?? '—'}</td><td><MatchDetail d={l.match_detail} /></td>
            <td>{canReviewLinks(user) ? <DecisionButtons assetCode={l.asset_code} sourceRecordId={l.source_record_id} onDone={(m) => { setMsg(m); setV((x) => x + 1) }} /> : null}</td></tr>)}</tbody></table></div>
      </>}
    </div>
  )
}
