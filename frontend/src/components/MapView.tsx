import { useEffect, useRef, useState } from 'react'
import maplibregl, { type GeoJSONSource, type LngLatBoundsLike, type Map as MlMap } from 'maplibre-gl'
import { api } from '../api'
import { BASEMAPS, DEFAULT_BASEMAP, TILES_BASE, type BasemapId } from '../config'
import { SEVERITY_COLORS } from '../util'

const TELANGANA: LngLatBoundsLike = [[77.2, 15.8], [81.3, 19.95]]
const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] }
const TILE_SOURCE = 'llw_boundary_tiles'

function bboxOf(geom: GeoJSON.Geometry | null | undefined): [number, number, number, number] | null {
  if (!geom) return null
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === 'number') {
      const [x, y] = c as number[]; x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y)
    } else if (Array.isArray(c)) c.forEach(walk)
  }
  walk((geom as GeoJSON.Polygon).coordinates)
  return isFinite(x0) ? [x0, y0, x1, y1] : null
}

const sevColor: maplibregl.ExpressionSpecification = ['match', ['get', 'severity_label'],
  'HIGH', SEVERITY_COLORS.HIGH, 'MEDIUM', SEVERITY_COLORS.MEDIUM, 'LOW', SEVERITY_COLORS.LOW, SEVERITY_COLORS.UNRATED]

interface Props {
  /** Alerts as points (format=centroids, every match) or polygons; drawn as severity-coloured circles. */
  alerts: GeoJSON.FeatureCollection | null; selected?: string; onSelect: (code: string) => void
  /** Geometry to frame (e.g. an asset's governing boundary). */
  focus?: GeoJSON.Geometry | null
  /** Polygon of the selected alert, outlined in magenta. */
  selectedGeom?: GeoJSON.Geometry | null
  boundaries?: GeoJSON.FeatureCollection | null; compact?: boolean
}

/** MapLibre map: free raster basemap, asset boundaries styled by type, one point per alert by severity
 *  (reverted alerts faded), the selected alert's polygon. */
export default function MapView({ alerts, selected, onSelect, focus, selectedGeom, boundaries, compact }: Props) {
  const el = useRef<HTMLDivElement>(null)
  const map = useRef<MlMap | null>(null)
  const [ready, setReady] = useState(false)
  const [basemap, setBasemap] = useState<BasemapId>(() => (localStorage.getItem('llw.basemap') as BasemapId) || DEFAULT_BASEMAP)
  const [tilesMode, setTilesMode] = useState<'martin' | 'geojson' | null>(boundaries ? 'geojson' : null)
  const fitted = useRef(false)
  const zoomedFor = useRef<string | null>(null)
  const bndReq = useRef(0)

  // ---- create map once
  useEffect(() => {
    if (!el.current) return
    const b = BASEMAPS[basemap]
    const m = new maplibregl.Map({
      container: el.current,
      style: {
        version: 8,
        sources: { basemap: { type: 'raster', tiles: b.tiles, tileSize: 256, attribution: b.attribution, maxzoom: b.maxzoom } },
        layers: [{ id: 'basemap', type: 'raster', source: 'basemap' }],
      },
      bounds: TELANGANA, attributionControl: { compact: true }, maxZoom: 19,
    })
    m.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), 'top-right')
    m.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-left')
    m.on('load', () => setReady(true))
    map.current = m
    if (import.meta.env.DEV && !compact) (window as unknown as { __llwMap?: MlMap }).__llwMap = m   // e2e hook, dev only
    return () => { m.remove(); map.current = null }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // ---- basemap switch
  useEffect(() => {
    const m = map.current
    if (!m || !ready) return
    localStorage.setItem('llw.basemap', basemap)
    const b = BASEMAPS[basemap]
    const before = m.getLayer('bnd-fill') ? 'bnd-fill' : undefined
    if (m.getLayer('basemap')) m.removeLayer('basemap')
    if (m.getSource('basemap')) m.removeSource('basemap')
    m.addSource('basemap', { type: 'raster', tiles: b.tiles, tileSize: 256, attribution: b.attribution, maxzoom: b.maxzoom })
    m.addLayer({ id: 'basemap', type: 'raster', source: 'basemap' }, before)
  }, [basemap, ready])

  // ---- decide Martin vector tiles vs API GeoJSON for boundaries
  useEffect(() => {
    if (boundaries || tilesMode) return
    fetch(`${TILES_BASE}/catalog`, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((c) => setTilesMode(c?.tiles?.[TILE_SOURCE] ? 'martin' : 'geojson'))
      .catch(() => setTilesMode('geojson'))
  }, [boundaries, tilesMode])

  // ---- layers
  useEffect(() => {
    const m = map.current
    if (!m || !ready || !tilesMode || m.getSource('bnd')) return
    if (tilesMode === 'martin') {
      m.addSource('bnd', { type: 'vector', tiles: [`${window.location.origin}${TILES_BASE}/${TILE_SOURCE}/{z}/{x}/{y}`], minzoom: 0, maxzoom: 16 })
    } else {
      m.addSource('bnd', { type: 'geojson', data: boundaries ?? EMPTY })
    }
    const sl = tilesMode === 'martin' ? { 'source-layer': TILE_SOURCE } : {}
    const gov: maplibregl.FilterSpecification = ['==', ['get', 'is_governing'], true]
    m.addLayer({ id: 'bnd-fill', type: 'fill', source: 'bnd', ...sl, filter: gov, paint: { 'fill-color': '#4fa3d9', 'fill-opacity': 0.18 } })
    m.addLayer({ id: 'bnd-other', type: 'line', source: 'bnd', ...sl,
      filter: ['all', ['!=', ['get', 'is_governing'], true], ['!', ['in', ['get', 'btype'], ['literal', ['BUFFER_DERIVED', 'BUFFER_NOTIFIED', 'OBSERVED_MAX_EXTENT']]]]],
      paint: { 'line-color': '#5c6bc0', 'line-width': 1, 'line-opacity': 0.8 } })
    m.addLayer({ id: 'bnd-maxext', type: 'line', source: 'bnd', ...sl, filter: ['==', ['get', 'btype'], 'OBSERVED_MAX_EXTENT'],
      paint: { 'line-color': '#29b6f6', 'line-width': 1, 'line-dasharray': [1, 2] } })
    m.addLayer({ id: 'bnd-buffer', type: 'line', source: 'bnd', ...sl, filter: ['in', ['get', 'btype'], ['literal', ['BUFFER_DERIVED', 'BUFFER_NOTIFIED']]],
      paint: { 'line-color': '#00838f', 'line-width': 1.4, 'line-dasharray': [3, 2] } })
    m.addLayer({ id: 'bnd-gov', type: 'line', source: 'bnd', ...sl, filter: gov, paint: { 'line-color': '#0d47a1', 'line-width': 2 } })
    m.addSource('alerts', { type: 'geojson', data: EMPTY })
    m.addSource('alert-pts', { type: 'geojson', data: EMPTY })
    m.addSource('alert-focus', { type: 'geojson', data: EMPTY })
    const reverted: maplibregl.ExpressionSpecification = ['==', ['get', 'reverted'], true]
    m.addLayer({ id: 'alert-fill', type: 'fill', source: 'alerts', paint: { 'fill-color': sevColor, 'fill-opacity': 0.45 } })
    m.addLayer({ id: 'alert-line', type: 'line', source: 'alerts', paint: { 'line-color': sevColor, 'line-width': 2 } })
    m.addLayer({ id: 'alert-focus-fill', type: 'fill', source: 'alert-focus', paint: { 'fill-color': '#ff00c8', 'fill-opacity': 0.2 } })
    m.addLayer({ id: 'alert-focus-line', type: 'line', source: 'alert-focus', paint: { 'line-color': '#ff00c8', 'line-width': 3 } })
    m.addLayer({ id: 'alert-pts', type: 'circle', source: 'alert-pts',
      paint: { 'circle-color': sevColor, 'circle-radius': ['interpolate', ['linear'], ['zoom'], 7, 4, 12, 7, 16, 9],
               'circle-opacity': ['case', reverted, 0.35, 0.95],
               'circle-stroke-color': ['case', reverted, '#616161', '#fff'], 'circle-stroke-width': ['case', reverted, 1, 2] } })
    m.addLayer({ id: 'alert-sel', type: 'circle', source: 'alert-pts', filter: ['==', ['get', 'alert_code'], ''],
      paint: { 'circle-radius': 11, 'circle-color': 'rgba(0,0,0,0)', 'circle-stroke-color': '#ff00c8', 'circle-stroke-width': 3 } })
    for (const id of ['alert-fill', 'alert-pts']) {
      m.on('click', id, (e) => { const c = e.features?.[0]?.properties?.alert_code; if (c) onSelect(c) })
      m.on('mouseenter', id, () => { m.getCanvas().style.cursor = 'pointer' })
      m.on('mouseleave', id, () => { m.getCanvas().style.cursor = '' })
    }
    m.on('click', 'bnd-fill', (e) => {
      if (m.queryRenderedFeatures(e.point, { layers: ['alert-fill', 'alert-pts'] }).length) return
      const p = e.features?.[0]?.properties
      if (!p) return
      const div = document.createElement('div')
      const strong = document.createElement('strong'); strong.textContent = p.primary_name ?? p.asset_code
      const sub = document.createElement('div'); sub.className = 'tiny'
      sub.textContent = `${p.asset_code} · governing: ${String(p.btype).replace(/_/g, ' ')} (${p.lstatus})`
      const a = document.createElement('a'); a.href = `#/asset/${encodeURIComponent(p.asset_code)}`; a.textContent = 'Open asset page →'
      div.append(strong, sub, a)
      new maplibregl.Popup({ closeButton: true }).setLngLat(e.lngLat).setDOMContent(div).addTo(m)
    })
    if (tilesMode === 'geojson' && !boundaries) {
      const load = () => {
        const id = ++bndReq.current          // only the latest viewport's response is applied
        if (m.getZoom() < 11) return (m.getSource('bnd') as GeoJSONSource).setData(EMPTY)
        const b = m.getBounds()
        api.get<GeoJSON.FeatureCollection>('/map/boundaries', { bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((v) => v.toFixed(5)).join(',') })
          .then((fc) => { if (id === bndReq.current) (m.getSource('bnd') as GeoJSONSource | undefined)?.setData(fc) }).catch(() => {})
      }
      m.on('moveend', load); load()
    }
  }, [ready, tilesMode, boundaries, onSelect])

  // ---- data updates
  useEffect(() => {
    const m = map.current
    if (!m || !ready || !m.getSource('alerts')) return
    const fc = alerts ?? EMPTY
    const polys = fc.features.filter((f) => f.geometry && f.geometry.type !== 'Point')
    ;(m.getSource('alerts') as GeoJSONSource).setData({ type: 'FeatureCollection', features: polys })
    ;(m.getSource('alert-pts') as GeoJSONSource).setData({
      type: 'FeatureCollection',
      features: fc.features.map((f) => (f.geometry?.type === 'Point' ? f
        : { type: 'Feature', properties: f.properties, geometry: { type: 'Point', coordinates: [f.properties!.lon, f.properties!.lat] } })),
    })
    if (!fitted.current && fc.features.length && !selected && !focus) {
      const bb = fc.features.map((f) => bboxOf(f.geometry)).filter(Boolean) as number[][]
      m.fitBounds([[Math.min(...bb.map((b) => b[0])), Math.min(...bb.map((b) => b[1]))], [Math.max(...bb.map((b) => b[2])), Math.max(...bb.map((b) => b[3]))]], { padding: 60, maxZoom: 14, duration: 0 })
      fitted.current = true
    }
  }, [alerts, ready, tilesMode, selected, focus])

  useEffect(() => {
    const m = map.current
    if (!m || !ready || !boundaries || !m.getSource('bnd')) return
    ;(m.getSource('bnd') as GeoJSONSource).setData(boundaries)
  }, [boundaries, ready, tilesMode])

  useEffect(() => {
    const m = map.current
    if (!m || !ready || !m.getLayer('alert-sel')) return
    m.setFilter('alert-sel', ['==', ['get', 'alert_code'], selected ?? ''])
    ;(m.getSource('alert-focus') as GeoJSONSource).setData(selected && selectedGeom
      ? { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: selectedGeom }] } : EMPTY)
    // zoom once per selection / focus (better geometry may arrive later), never again on a list refresh
    const f = alerts?.features.find((x) => x.properties?.alert_code === selected)
    const geom = selectedGeom ?? focus ?? f?.geometry
    const key = `${selected ?? ''}|${selectedGeom ? 'poly' : focus ? 'focus' : f ? 'pt' : ''}`
    if (!geom || zoomedFor.current === key) return
    const bb = bboxOf(geom)
    if (bb) {
      m.fitBounds([[bb[0], bb[1]], [bb[2], bb[3]]], { padding: compact ? 30 : 140, maxZoom: 16, duration: 600 })
      fitted.current = true; zoomedFor.current = key
    }
  }, [selected, focus, selectedGeom, alerts, ready, tilesMode, compact])

  return (
    <section className={`mapwrap ${compact ? 'compact' : ''}`} aria-label="Map">
      <div ref={el} className="map" />
      <div className="map-legend card">
        <div><span className="lg-line solid" /> Governing boundary</div>
        <div><span className="lg-line dashed" /> Buffer (derived/notified)</div>
        <div><span className="lg-line other" /> Other recorded boundary</div>
        <div><span className="lg-line dotted" /> Observed max water extent</div>
        <div className="lg-sev">Alerts: {(['HIGH', 'MEDIUM', 'LOW'] as const).map((s) => <span key={s}><i style={{ background: SEVERITY_COLORS[s] }} />{s.toLowerCase()}</span>)}
          <span><i className="faded" />reverted</span></div>
        {alerts && 'numberMatched' in alerts && <div className="tiny muted">{(alerts as { numberMatched: number }).numberMatched} alerts on map</div>}
        <label className="tiny">Basemap <select value={basemap} onChange={(e) => setBasemap(e.target.value as BasemapId)}>
          {Object.entries(BASEMAPS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
        </select></label>
        {tilesMode && <div className="tiny muted">Boundaries: {tilesMode === 'martin' ? 'vector tiles' : 'API GeoJSON (zoom ≥ 11)'}</div>}
      </div>
    </section>
  )
}
