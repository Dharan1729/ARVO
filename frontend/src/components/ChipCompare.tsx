import { useEffect, useState } from 'react'
import { api, url, type Evidence } from '../api'

interface DateRow { date: string; asset_valid_fraction: number | null; cell_valid_fraction: number; has_landstate: boolean }
interface Cls { id: number; code: string; name: string; color: string }
let classCache: Cls[] | null = null
type Product = 'rgb' | 'landstate' | 'swir'

/** Before/after viewer: swipe slider or side-by-side; evidence chips by default, any observation date on demand. */
export default function ChipCompare({ assetCode, alertCode, evidence }: { assetCode: string; alertCode: string; evidence: Evidence[] }) {
  const ev = (k: string) => evidence.find((e) => e.kind === k)
  const defBefore = ev('CHIP_BEFORE')?.obs_date ?? ''
  const defAfter = ev('CHIP_AFTER')?.obs_date ?? ''
  const [product, setProduct] = useState<Product>('rgb')
  const [mode, setMode] = useState<'swipe' | 'side'>('swipe')
  const [pos, setPos] = useState(50)
  const [dates, setDates] = useState<DateRow[]>([])
  const [before, setBefore] = useState(defBefore)
  const [after, setAfter] = useState(defAfter)
  const [classes, setClasses] = useState<Cls[]>(classCache ?? [])
  const [broken, setBroken] = useState<Record<string, boolean>>({})
  useEffect(() => {
    api.get<{ dates: DateRow[] }>(`/assets/${encodeURIComponent(assetCode)}/observations`).then((r) => {
      setDates(r.dates)
      if (!defBefore && r.dates.length > 1) setBefore(r.dates[0].date)
      if (!defAfter && r.dates.length) setAfter(r.dates[r.dates.length - 1].date)
    }).catch(() => {})
    if (!classCache) api.get<Cls[]>('/meta/classes').then((c) => { classCache = c; setClasses(c) }).catch(() => {})
  }, [assetCode]) // eslint-disable-line react-hooks/exhaustive-deps

  const src = (date: string, which: 'BEFORE' | 'AFTER') => {
    if (!date) return null
    const kind = product === 'rgb' ? `CHIP_${which}` : product === 'landstate' ? `CLASS_${which}` : `SWIR_${which}`
    const frozen = kind ? evidence.find((e) => e.kind === kind && e.obs_date === date && e.url) : undefined
    if (frozen?.url) return url(frozen.url)            // immutable evidence file (SHA-256 recorded)
    return url(`/assets/${encodeURIComponent(assetCode)}/observations/${date}/chip.png?product=${product}&alert=${encodeURIComponent(alertCode)}`)
  }
  const b = src(before, 'BEFORE'), a = src(after, 'AFTER')
  const vf = (d: string) => { const r = dates.find((x) => x.date === d); const v = r?.asset_valid_fraction ?? r?.cell_valid_fraction; return v == null ? '' : ` (valid ${(v * 100).toFixed(0)}%)` }
  const dateSelect = (v: string, set: (s: string) => void, label: string) => (
    <label className="inline tiny">{label}
      <select value={v} onChange={(e) => set(e.target.value)}>
        {!dates.some((d) => d.date === v) && v && <option value={v}>{v}</option>}
        {dates.map((d) => <option key={d.date} value={d.date}>{d.date}{vf(d.date)}</option>)}
      </select>
    </label>
  )
  const img = (s: string | null, alt: string) => s && !broken[s]
    ? <img src={s} alt={alt} onError={() => setBroken((x) => ({ ...x, [s]: true }))} draggable={false} />
    : <div className="chip-missing">No image for this date/product</div>

  return (
    <div className="chips">
      <div className="row wrap gap">
        <div className="seg" role="group" aria-label="Image product">
          {(['rgb', 'landstate', 'swir'] as Product[]).map((p) => (
            <button key={p} className={product === p ? 'on' : ''} onClick={() => setProduct(p)}>
              {p === 'rgb' ? 'True colour' : p === 'landstate' ? 'Land-state classes' : 'SWIR false colour'}
            </button>))}
        </div>
        <div className="seg" role="group" aria-label="Compare mode">
          <button className={mode === 'swipe' ? 'on' : ''} onClick={() => setMode('swipe')}>Swipe</button>
          <button className={mode === 'side' ? 'on' : ''} onClick={() => setMode('side')}>Side by side</button>
        </div>
      </div>
      <div className="row wrap gap">{dateSelect(before, setBefore, 'Before')}{dateSelect(after, setAfter, 'After')}</div>
      {mode === 'side' ? (
        <div className="side">
          <figure>{img(b, `Before ${before}`)}<figcaption>Before · {before || '—'} · Sentinel-2</figcaption></figure>
          <figure>{img(a, `After ${after}`)}<figcaption>After · {after || '—'} · Sentinel-2</figcaption></figure>
        </div>
      ) : (
        <figure className="swipe">
          <div className="swipe-stage">
            {img(a, `After ${after}`)}
            <div className="swipe-top" style={{ clipPath: `inset(0 ${100 - pos}% 0 0)` }}>{img(b, `Before ${before}`)}</div>
            <div className="swipe-handle" style={{ left: `${pos}%` }} aria-hidden />
            <span className="swipe-tag l">{before}</span><span className="swipe-tag r">{after}</span>
          </div>
          <input type="range" min={0} max={100} value={pos} onChange={(e) => setPos(+e.target.value)} aria-label="Swipe between before and after" />
          <figcaption>Drag to compare · left: before {before} · right: after {after} · Sentinel-2 L2A</figcaption>
        </figure>
      )}
      <div className="tiny muted overlay-key">
        <span><i className="k gov" />governing boundary</span><span><i className="k buf" />buffer</span><span><i className="k alr" />change polygon</span>
      </div>
      {product === 'landstate' && classes.length > 0 && (
        <ul className="class-legend" aria-label="Land-state classes">
          {classes.map((c) => <li key={c.id}><i style={{ background: c.color }} />{c.code} · {c.name.replace(/_/g, ' ')}</li>)}
          <li><i style={{ background: '#464646' }} />no data / cloud</li>
        </ul>
      )}
    </div>
  )
}
