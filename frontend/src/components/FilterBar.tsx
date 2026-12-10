import { useEffect, useRef, useState } from 'react'
import { api, isAbort } from '../api'
import { go } from '../router'
import { ALL_STATUSES, human } from '../util'

export interface Filters {
  district: string; mandal: string; status: string; severity: string; month: string; q: string
  reverted?: '' | 'hide' | 'only'; ctype?: string
}
export const EMPTY_FILTERS: Filters = { district: '', mandal: '', status: 'OPEN', severity: '', month: '', q: '', reverted: '', ctype: '' }
type FilterUpdate = Filters | ((prev: Filters) => Filters)
interface District { code: string; name: string | null; assets: number; mandals: string[] }
interface AssetHit { asset_code: string; primary_name: string | null; district_name: string | null; kind: string }

export function filterParams(f: Filters) {
  return {
    district: f.district || undefined, mandal: f.mandal || undefined,
    status: f.status && f.status !== 'OPEN' ? f.status : undefined, open_only: f.status === 'OPEN' ? true : undefined,
    severity: f.severity || undefined, month: f.month || undefined, q: f.q || undefined,
    reverted: f.reverted || undefined, change_type: f.ctype || undefined,
  }
}

let monthsCache: string[] | null = null

export default function FilterBar({ value, onChange }: { value: Filters; onChange: (f: FilterUpdate) => void }) {
  const [districts, setDistricts] = useState<District[]>([])
  const [months, setMonths] = useState<string[]>(monthsCache ?? [])
  const [q, setQ] = useState(value.q)
  const [hits, setHits] = useState<AssetHit[]>([])
  const [open, setOpen] = useState(false)
  const hitReq = useRef<AbortController | null>(null)
  useEffect(() => { api.get<District[]>('/stats/districts').then(setDistricts).catch(() => {}) }, [])
  // M3: month choices come from the data (alert monitoring months in scope), not the last N calendar months
  useEffect(() => {
    if (!monthsCache) api.get<{ alert_months: string[] }>('/stats/months').then((r) => { monthsCache = r.alert_months; setMonths(r.alert_months) }).catch(() => {})
  }, [])
  useEffect(() => { if (value.q !== q && value.q === '') setQ('') }, [value.q]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const t = setTimeout(() => {
      // functional update: a dropdown changed during the debounce is not overwritten by a stale copy of the filters
      onChange((prev) => (prev.q === q ? prev : { ...prev, q }))
      hitReq.current?.abort()
      if (q.trim().length >= 2) {
        const ac = new AbortController(); hitReq.current = ac
        api.get<{ items: AssetHit[] }>('/assets', { q, limit: 8 }, ac.signal)
          .then((r) => { setHits(r.items); setOpen(true) })
          .catch((e) => { if (!isAbort(e)) setHits([]) })
      } else { setHits([]); setOpen(false) }
    }, 300)
    return () => clearTimeout(t)
  }, [q]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => hitReq.current?.abort(), [])
  const set = (k: keyof Filters) => (e: React.ChangeEvent<HTMLSelectElement>) => {
    const v = e.target.value
    onChange((prev) => ({ ...prev, [k]: v, ...(k === 'district' ? { mandal: '' } : {}) }))
  }
  const mandals = districts.find((d) => (d.name ?? d.code) === value.district)?.mandals ?? []
  const monthOpts = value.month && !months.includes(value.month) ? [value.month, ...months] : months
  const dirty = value.district || value.mandal || value.status !== 'OPEN' || value.severity || value.month || value.q || value.reverted || value.ctype
  return (
    <div className="filterbar" role="search">
      <label>District<select value={value.district} onChange={set('district')}>
        <option value="">All</option>
        {districts.map((d) => <option key={d.code} value={d.name ?? d.code}>{d.name ?? d.code}</option>)}
      </select></label>
      <label>Mandal<select value={value.mandal} onChange={set('mandal')} disabled={!mandals.length}>
        <option value="">All</option>
        {mandals.map((m) => <option key={m} value={m}>{m}</option>)}
      </select></label>
      <label>Status<select value={value.status} onChange={set('status')}>
        <option value="OPEN">Open (needs action)</option>
        <option value="">All statuses</option>
        {ALL_STATUSES.map((s) => <option key={s} value={s}>{human(s)}</option>)}
      </select></label>
      <label>Severity<select value={value.severity} onChange={set('severity')}>
        <option value="">All</option>
        {['HIGH', 'MEDIUM', 'LOW'].map((s) => <option key={s} value={s}>{human(s)}</option>)}
      </select></label>
      <label>Change<select value={value.ctype ?? ''} onChange={set('ctype')}>
        <option value="">All</option>
        {['BUILT', 'FILL', 'AGRI_INGRESS', 'WATER_LOSS'].map((s) => <option key={s} value={s}>{human(s)}</option>)}
      </select></label>
      <label>Reverted<select value={value.reverted ?? ''} onChange={set('reverted')}>
        <option value="">Show (ranked last)</option>
        <option value="hide">Hide reverted</option>
        <option value="only">Only reverted</option>
      </select></label>
      <label>Month<select value={value.month} onChange={set('month')}>
        <option value="">All</option>
        {monthOpts.map((m) => <option key={m} value={m}>{m}</option>)}
      </select></label>
      <div className="search" onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOpen(false) }}>
        <label>Search<input type="search" placeholder="Lake name, alert/asset code, HMDA Lake ID, survey no." value={q}
          onChange={(e) => setQ(e.target.value)} onFocus={() => hits.length && setOpen(true)}
          onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false) }}
          aria-describedby="search-hint" aria-expanded={open && hits.length > 0} aria-controls="search-hits" /></label>
        <span id="search-hint" className="sr-only">Filters the alert queue; matching assets are listed below</span>
        {open && hits.length > 0 && (
          <ul id="search-hits" className="hits card" role="listbox" aria-label="Matching assets"
            onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false) }}>
            {hits.map((h) => (
              <li key={h.asset_code}><button className="linklike" onClick={() => { setOpen(false); go('asset', h.asset_code) }}>
                <strong>{h.primary_name ?? h.asset_code}</strong> <span className="muted">{h.asset_code} · {human(h.kind)} · {h.district_name}</span>
              </button></li>
            ))}
          </ul>
        )}
      </div>
      {dirty && (
        <button className="btn small ghost" onClick={() => { setQ(''); onChange(EMPTY_FILTERS) }}>Reset</button>
      )}
    </div>
  )
}
