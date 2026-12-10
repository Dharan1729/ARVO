import { useCallback, useEffect, useRef, useState } from 'react'
import { api, isAbort, type AlertRow, type Page, type User } from '../api'
import { go } from '../router'
import FilterBar, { EMPTY_FILTERS, type Filters, filterParams } from './FilterBar'
import AlertQueue from './AlertQueue'
import MapView from './MapView'
import EvidencePanel from './EvidencePanel'

const PAGE = 100            // queue page size; "Load more" appends the next page (QA M2)
const MAP_MAX = 20000       // map: one point per alert for every match (format=centroids)

export default function Workspace({ user, selected }: { user: User; selected?: string }) {
  const [filters, setFilters] = useState<Filters>(() => {
    try { return { ...EMPTY_FILTERS, ...JSON.parse(sessionStorage.getItem('llw.filters') ?? '{}') } } catch { return EMPTY_FILTERS }
  })
  const [sort, setSort] = useState('severity')
  const [page, setPage] = useState<Page<AlertRow> | null>(null)
  const [geo, setGeo] = useState<GeoJSON.FeatureCollection | null>(null)
  const [focus, setFocus] = useState<GeoJSON.Geometry | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [version, setVersion] = useState(0)
  const listReq = useRef<AbortController | null>(null)

  useEffect(() => { sessionStorage.setItem('llw.filters', JSON.stringify(filters)) }, [filters])

  // QA M1: every filter/sort change aborts the requests of the previous one, so a slow stale response can never
  // replace the result of the latest filters (latest request wins).
  useEffect(() => {
    const p = filterParams(filters)
    const ac = new AbortController()
    listReq.current?.abort(); listReq.current = ac
    setError(null); setPage(null)
    api.get<Page<AlertRow>>('/alerts', { ...p, sort, limit: PAGE, offset: 0 }, ac.signal)
      .then(setPage).catch((e) => { if (!isAbort(e)) setError(e.message) })
    api.get<GeoJSON.FeatureCollection>('/alerts', { ...p, format: 'centroids', limit: MAP_MAX }, ac.signal)
      .then(setGeo).catch((e) => { if (!isAbort(e)) setGeo(null) })
    return () => ac.abort()
  }, [filters, sort, version])

  const loadMore = useCallback(() => {
    if (!page || page.items.length >= page.total || loadingMore) return
    const ac = listReq.current
    setLoadingMore(true)
    api.get<Page<AlertRow>>('/alerts', { ...filterParams(filters), sort, limit: PAGE, offset: page.items.length }, ac?.signal)
      .then((next) => setPage((cur) => (cur && cur.items.length === next.offset
        ? { ...next, items: [...cur.items, ...next.items.filter((i) => !cur.items.some((c) => c.alert_code === i.alert_code))] }
        : cur)))
      .catch((e) => { if (!isAbort(e)) setError(e.message) })
      .finally(() => setLoadingMore(false))
  }, [page, filters, sort, loadingMore])

  // polygon of the selected alert (the map feed is points only)
  useEffect(() => {
    setFocus(null)
    if (!selected) return
    const ac = new AbortController()
    api.get<GeoJSON.FeatureCollection>('/alerts', { q: selected, format: 'geojson', limit: 5 }, ac.signal)
      .then((fc) => setFocus(fc.features.find((f) => f.properties?.alert_code === selected)?.geometry ?? null))
      .catch(() => {})
    return () => ac.abort()
  }, [selected])

  const refresh = useCallback(() => setVersion((v) => v + 1), [])
  const select = useCallback((code: string | null) => (code ? go('alert', code) : go('queue')), [])

  return (
    <div className={`workspace ${selected ? 'with-panel' : ''}`}>
      <FilterBar value={filters} onChange={setFilters} />
      <AlertQueue page={page} error={error} sort={sort} onSort={setSort} selected={selected} onSelect={select}
        user={user} onChanged={refresh} onLoadMore={loadMore} loadingMore={loadingMore} />
      <MapView alerts={geo} selected={selected} onSelect={select} selectedGeom={focus} />
      {selected && <EvidencePanel key={selected} code={selected} user={user} onClose={() => select(null)} onChanged={refresh} />}
    </div>
  )
}
