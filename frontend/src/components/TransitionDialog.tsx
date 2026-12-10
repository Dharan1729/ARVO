import { useEffect, useState, type FormEvent } from 'react'
import { api, type Lifecycle } from '../api'
import { human } from '../util'

interface Props {
  codes: string[]; toStatus: string; requiresReason: boolean; label?: string
  onClose: () => void; onDone: (msg: string) => void
}
let lifecycleCache: Lifecycle | null = null

/** Confirm a lifecycle transition (single or bulk); reason code mandatory for dismissal. */
export default function TransitionDialog({ codes, toStatus, requiresReason, label, onClose, onDone }: Props) {
  const [reasons, setReasons] = useState<string[]>(lifecycleCache?.dismiss_reasons ?? [])
  const [reason, setReason] = useState('')
  const [comment, setComment] = useState('')
  const [assignee, setAssignee] = useState('')
  const [due, setDue] = useState('')
  const [mergedInto, setMergedInto] = useState('')
  const [inspectors, setInspectors] = useState<{ username: string; name: string | null; roles?: string[] }[]>([])
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!lifecycleCache) api.get<Lifecycle>('/alerts/lifecycle').then((l) => { lifecycleCache = l; setReasons(l.dismiss_reasons) })
    // only users with a field role whose jurisdiction covers the alert (single) or overlaps the caller's (bulk)
    if (toStatus === 'ASSIGNED_FIELD') api.get<{ username: string; name: string | null; roles: string[] }[]>('/users', { alert: codes.length === 1 ? codes[0] : undefined })
      .then(setInspectors).catch((e) => setErr(`Could not load assignable users: ${e.message}`))
  }, [toStatus]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k)
  }, [onClose])

  async function submit(e: FormEvent) {
    e.preventDefault(); setErr(null)
    if (requiresReason && !reason) return setErr('Select a reason code')
    if (reason === 'OTHER' && !comment.trim()) return setErr('A comment is required for reason OTHER')
    setBusy(true)
    const body = {
      to_status: toStatus, reason_code: reason || undefined, comment: comment || undefined,
      // due at the END of the chosen local day (new Date('YYYY-MM-DD') is UTC midnight: overdue at 05:30 IST)
      assignee: assignee || undefined, due_at: due ? new Date(`${due}T23:59:59`).toISOString() : undefined,
      merged_into: mergedInto || undefined,
    }
    try {
      if (codes.length === 1) {
        await api.post(`/alerts/${encodeURIComponent(codes[0])}/transition`, body)
        onDone(`${codes[0]} → ${human(toStatus)}`)
      } else {
        const r = await api.post<{ applied: number; failed: number; results: { ok: boolean; alert_code: string; error?: string }[] }>(
          '/alerts/bulk-transition', { ...body, alert_codes: codes })
        const fails = r.results.filter((x) => !x.ok).map((x) => `${x.alert_code}: ${x.error}`)
        onDone(`${r.applied} moved to ${human(toStatus)}${fails.length ? `; ${r.failed} skipped (${fails.join('; ')})` : ''}`)
      }
    } catch (ex) { setErr((ex as Error).message); setBusy(false) }
  }
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal card" role="dialog" aria-modal="true" aria-labelledby="td-title" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2 id="td-title">{label ?? human(toStatus)}</h2>
        <p className="muted">{codes.length === 1 ? codes[0] : `${codes.length} alerts`} → <strong>{human(toStatus)}</strong></p>
        {requiresReason && (
          <label>Reason code (required)
            <select value={reason} onChange={(e) => setReason(e.target.value)} required autoFocus>
              <option value="">Select…</option>
              {reasons.map((r) => <option key={r} value={r}>{human(r)}</option>)}
            </select>
          </label>
        )}
        {toStatus === 'ASSIGNED_FIELD' && (<>
          <label>Field inspector<select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
            <option value="">(unassigned)</option>
            {inspectors.map((u) => <option key={u.username} value={u.username}>{u.name ?? u.username} ({u.username}{u.roles?.includes('FIELD_INSPECTOR') ? '' : ', officer'})</option>)}
          </select></label>
          <label>Due by (SLA)<input type="date" value={due} onChange={(e) => setDue(e.target.value)} /></label>
        </>)}
        {toStatus === 'MERGED' && (
          <label>Duplicate of alert code (required)<input value={mergedInto} onChange={(e) => setMergedInto(e.target.value.trim())} required /></label>
        )}
        <label>Comment{reason === 'OTHER' ? ' (required)' : ''}<textarea rows={3} value={comment} onChange={(e) => setComment(e.target.value)} maxLength={4000} /></label>
        {err && <div className="error" role="alert">{err}</div>}
        <div className="row end">
          <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
          <button className="btn primary" disabled={busy}>{busy ? 'Saving…' : 'Confirm'}</button>
        </div>
        <p className="tiny muted">Recorded with your name, time and IP in the tamper-evident audit log.</p>
      </form>
    </div>
  )
}
