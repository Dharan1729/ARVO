import { useEffect, useMemo, useState } from 'react'
import type { AlertRow, Page, User } from '../api'
import { fmtArea, human } from '../util'
import { RevertedTag, SeverityChip, StatusBadge } from './Badges'
import TransitionDialog from './TransitionDialog'

interface Props {
  page: Page<AlertRow> | null; error: string | null; sort: string; onSort: (s: string) => void
  selected?: string; onSelect: (c: string) => void; user: User; onChanged: () => void
  onLoadMore: () => void; loadingMore: boolean
}
const DESK = ['ADMIN', 'MONITORING_OFFICER', 'GIS_ANALYST']

/** "4,400 m² of 5.24 ha inside" — leads with the part inside the governing boundary (QA B2). */
function areaText(a: AlertRow) {
  if (a.area_m2 == null) return '—'
  if (a.inside_m2 == null) return fmtArea(a.area_m2)
  if (a.inside_m2 >= a.area_m2 * 0.995) return `${fmtArea(a.area_m2)} inside`
  return `${a.inside_m2 > 0 ? fmtArea(a.inside_m2) : 'none'} of ${fmtArea(a.area_m2)} inside`
}

export default function AlertQueue({ page, error, sort, onSort, selected, onSelect, user, onChanged, onLoadMore, loadingMore }: Props) {
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [dialog, setDialog] = useState<{ to: string; reason: boolean } | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const canBulk = user.roles.some((r) => DESK.includes(r))
  const items = useMemo(() => page?.items ?? [], [page])
  const visible = useMemo(() => new Set(items.map((i) => i.alert_code)), [items])
  // A bulk action may only ever touch rows the user can see: prune ticks whenever the list changes
  // (filter, sort, refresh), so alerts ticked under an earlier filter are never dismissed by accident.
  useEffect(() => {
    setChecked((s) => {
      const n = new Set([...s].filter((c) => visible.has(c)))
      return n.size === s.size ? s : n
    })
  }, [visible])
  const toggle = (c: string) => setChecked((s) => { const n = new Set(s); if (n.has(c)) n.delete(c); else n.add(c); return n })
  const codes = [...checked].filter((c) => visible.has(c))
  const allChecked = items.length > 0 && items.every((i) => checked.has(i.alert_code))
  return (
    <section className="queue" aria-label="Alert queue">
      <div className="queue-head">
        <h2>Alert queue <span className="muted">{page ? `${page.total}` : ''}</span></h2>
        <label className="inline">Sort<select value={sort} onChange={(e) => onSort(e.target.value)}>
          <option value="severity">Severity</option><option value="newest">Newest first seen</option>
          <option value="oldest">Oldest (ageing)</option><option value="area">Area inside boundary</option><option value="confidence">Confidence</option>
        </select></label>
      </div>
      {canBulk && (
        <div className="bulkbar">
          <label className="inline"><input type="checkbox" aria-label="Select all shown"
            checked={allChecked}
            onChange={(e) => setChecked(e.target.checked ? new Set(items.map((i) => i.alert_code)) : new Set())} /> {codes.length || ''}</label>
          <button className="btn small" disabled={!codes.length} onClick={() => setDialog({ to: 'TRIAGED', reason: false })}>Triage</button>
          <button className="btn small" disabled={!codes.length} onClick={() => setDialog({ to: 'DISMISSED', reason: true })}>Dismiss…</button>
          <button className="btn small" disabled={!codes.length} onClick={() => setDialog({ to: 'ASSIGNED_FIELD', reason: false })}>Assign field…</button>
        </div>
      )}
      {msg && <div className="toast" role="status" onClick={() => setMsg(null)}>{msg}</div>}
      {error && <div className="error pad">{error}</div>}
      {!page && !error && <div className="pad muted">Loading…</div>}
      {page && !items.length && <div className="pad muted">No alerts match these filters.</div>}
      <ol className="alert-list">
        {items.map((a) => (
          <li key={a.alert_code} className={`${a.alert_code === selected ? 'sel' : ''}${a.reverted ? ' is-reverted' : ''}`}>
            {canBulk && <input type="checkbox" aria-label={`Select ${a.alert_code}`} checked={checked.has(a.alert_code)} onChange={() => toggle(a.alert_code)} />}
            <button className="alert-item" onClick={() => onSelect(a.alert_code)} aria-current={a.alert_code === selected}>
              <SeverityChip label={a.severity_label} reverted={a.reverted} />
              <span className="ai-main">
                <span className="ai-title">{a.asset_name ?? a.asset_code}</span>
                <span className="ai-sub muted">{a.alert_code} · {a.district ?? '—'}{a.mandal ? ` / ${a.mandal}` : ''}</span>
                <span className="ai-sub">{human(a.change_type)} · {areaText(a)} · mostly {human(a.zone).toLowerCase()}{a.provisional ? ' · provisional' : ''}</span>
              </span>
              <span className="ai-right">
                <StatusBadge status={a.status} />
                {a.reverted && <RevertedTag />}
                <span className={`tiny ${a.age_days > 30 ? 'warn-text' : 'muted'}`} title="Days since first seen">{a.age_days} d</span>
              </span>
            </button>
          </li>
        ))}
      </ol>
      {page && page.total > items.length && (
        <div className="pad tiny muted row between">
          <span>Showing {items.length} of {page.total}</span>
          <button className="btn small" onClick={onLoadMore} disabled={loadingMore}>{loadingMore ? 'Loading…' : `Load ${Math.min(100, page.total - items.length)} more`}</button>
        </div>
      )}
      {dialog && (
        <TransitionDialog codes={codes} toStatus={dialog.to} requiresReason={dialog.reason}
          onClose={() => setDialog(null)}
          onDone={(m) => { setDialog(null); setChecked(new Set()); setMsg(m); onChanged() }} />
      )}
    </section>
  )
}
