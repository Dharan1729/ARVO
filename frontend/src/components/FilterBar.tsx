import { useEffect, useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { ALL_STATUSES, human, recentMonths } from '../util'

export interface Filters { district: string; mandal: string; status: string; severity: string; month: string; q: string }
interface District { code: string; name: string | null; assets: number; mandals: string[] }
interface AssetHit { asset_code: string; primary_name: string | null; district_name: string | null; kind: string }

export function filterParams(f: Filters) {
  return {
    district: f.district || undefined, mandal: f.mandal || undefined,
    status: f.status && f.status !== 'OPEN' ? f.status : undefined, open_only: f.status === 'OPEN' ? true : undefined,
    severity: f.severity || undefined, month: f.month || undefined, q: f.q || undefined,
  }
}

export default function FilterBar({ value, onChange }: { value: Filters; onChange: (f: Filters) => void }) {
  const [districts, setDistricts] = useState<District[]>([])
  const [q, setQ] = useState(value.q)
  const [hits, setHits] = useState<AssetHit[]>([])
  useEffect(() => { api.get<District[]>('/stats/districts').then(setDistricts).catch(() => {}) }, [])
  useEffect(() => {
    const t = setTimeout(() => {
      if (q !== value.q) onChange({ ...value, q })
      if (q.trim().length >= 2) api.get<{ items: AssetHit[] }>('/assets', { q, limit: 8 }).then((r) => setHits(r.items)).catch(() => setHits([]))
      else setHits([])
    }, 300)
    return () => clearTimeout(t)
  }, [q]) // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: keyof Filters) => (e: React.ChangeEvent<HTMLSelectElement>) =>
    onChange({ ...value, [k]: e.target.value, ...(k === 'district' ? { mandal: '' } : {}) })
  const mandals = districts.find((d) => (d.name ?? d.code) === value.district)?.mandals ?? []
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
      <label>Month<select value={value.month} onChange={set('month')}>
        <option value="">All</option>
        {recentMonths().map((m) => <option key={m} value={m}>{m}</option>)}
      </select></label>
      <div className="search">
        <label>Search<input type="search" placeholder="Lake name, alert/asset code, HMDA Lake ID, survey no." value={q}
          onChange={(e) => setQ(e.target.value)} aria-describedby="search-hint" /></label>
        <span id="search-hint" className="sr-only">Filters the alert queue; matching assets are listed below</span>
        {hits.length > 0 && (
          <ul className="hits card" role="listbox" aria-label="Matching assets">
            {hits.map((h) => (
              <li key={h.asset_code}><button className="linklike" onClick={() => { setHits([]); go('asset', h.asset_code) }}>
                <strong>{h.primary_name ?? h.asset_code}</strong> <span className="muted">{h.asset_code} · {human(h.kind)} · {h.district_name}</span>
              </button></li>
            ))}
          </ul>
        )}
      </div>
      {(value.district || value.mandal || value.status !== 'OPEN' || value.severity || value.month || value.q) && (
        <button className="btn small ghost" onClick={() => { setQ(''); onChange({ district: '', mandal: '', status: 'OPEN', severity: '', month: '', q: '' }) }}>Reset</button>
      )}
    </div>
  )
}
