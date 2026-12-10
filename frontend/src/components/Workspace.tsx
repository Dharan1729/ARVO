import { useCallback, useEffect, useState } from 'react'
import { api, type AlertRow, type Page, type User } from '../api'
import { go } from '../router'
import FilterBar, { type Filters, filterParams } from './FilterBar'
import AlertQueue from './AlertQueue'
import MapView from './MapView'
import EvidencePanel from './EvidencePanel'

const INITIAL: Filters = { district: '', mandal: '', status: 'OPEN', severity: '', month: '', q: '' }

export default function Workspace({ user, selected }: { user: User; selected?: string }) {
  const [filters, setFilters] = useState<Filters>(() => {
    try { return { ...INITIAL, ...JSON.parse(sessionStorage.getItem('llw.filters') ?? '{}') } } catch { return INITIAL }
  })
  const [sort, setSort] = useState('severity')
  const [page, setPage] = useState<Page<AlertRow> | null>(null)
  const [geo, setGeo] = useState<GeoJSON.FeatureCollection | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)

  useEffect(() => { sessionStorage.setItem('llw.filters', JSON.stringify(filters)) }, [filters])

  useEffect(() => {
    const p = filterParams(filters)
    setError(null)
    api.get<Page<AlertRow>>('/alerts', { ...p, sort, limit: 200 }).then(setPage).catch((e) => setError(e.message))
    api.get<GeoJSON.FeatureCollection>('/alerts', { ...p, format: 'geojson', limit: 1000 }).then(setGeo).catch(() => setGeo(null))
  }, [filters, sort, version])

  const refresh = useCallback(() => setVersion((v) => v + 1), [])
  const select = useCallback((code: string | null) => (code ? go('alert', code) : go('queue')), [])

  return (
    <div className={`workspace ${selected ? 'with-panel' : ''}`}>
      <FilterBar value={filters} onChange={setFilters} />
      <AlertQueue page={page} error={error} sort={sort} onSort={setSort} selected={selected} onSelect={select}
        user={user} onChanged={refresh} />
      <MapView alerts={geo} selected={selected} onSelect={select} />
      {selected && <EvidencePanel key={selected} code={selected} user={user} onClose={() => select(null)} onChanged={refresh} />}
    </div>
  )
}
