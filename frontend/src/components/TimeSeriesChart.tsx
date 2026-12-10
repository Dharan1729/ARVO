import { useMemo, useRef, useState } from 'react'
import type { TimeSeries } from '../api'
import { fmtArea } from '../util'

const W = 560, H = 190, M = { l: 52, r: 12, t: 12, b: 34 }
const SERIES = '#2a78d6'

/** Water-area time series (observed, not legal). Months without a usable observation are shaded and labelled. */
export default function TimeSeriesChart({ ts, firstSeen }: { ts: TimeSeries; firstSeen?: string | null }) {
  const [hover, setHover] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  const svg = useRef<SVGSVGElement>(null)
  const isS1 = (c: string) => /sentinel-1|(^|[^a-z])s1([^a-z]|$)/i.test(c)
  const pts = ts.points.filter((p) => p.water_area_m2 != null && !isS1(p.collection))
  const s1n = ts.points.filter((p) => isS1(p.collection)).length
  const t0 = new Date(ts.months[0]?.month + '-01').getTime()
  const lastM = ts.months[ts.months.length - 1]?.month
  const t1 = lastM ? new Date(new Date(lastM + '-01').setMonth(new Date(lastM + '-01').getMonth() + 1)).getTime() : t0 + 1
  const maxY = Math.max(1, ...pts.map((p) => p.water_area_m2 as number)) * 1.1
  const x = (d: string | number) => M.l + ((new Date(d).getTime() - t0) / (t1 - t0)) * (W - M.l - M.r)
  const y = (v: number) => H - M.b - (v / maxY) * (H - M.t - M.b)
  const usable = pts.filter((p) => p.usable)
  const path = usable.map((p, i) => `${i ? 'L' : 'M'}${x(p.date).toFixed(1)},${y(p.water_area_m2!).toFixed(1)}`).join('')
  const ticks = useMemo(() => [0, 0.25, 0.5, 0.75, 1].map((f) => f * maxY / 1.1), [maxY])
  const unit = maxY > 20000 ? 'ha' : 'm²'
  const fmtY = (v: number) => unit === 'ha' ? (v / 10000).toFixed(1) : Math.round(v).toLocaleString('en-IN')

  function onMove(e: React.MouseEvent) {
    const r = svg.current!.getBoundingClientRect()
    const px = ((e.clientX - r.left) / r.width) * W
    let best = -1, bd = Infinity
    pts.forEach((p, i) => { const d = Math.abs(x(p.date) - px); if (d < bd) { bd = d; best = i } })
    setHover(bd < 30 ? best : null)
  }
  const hp = hover != null ? pts[hover] : null
  const gaps = ts.months.filter((m) => m.status !== 'OBSERVED')

  return (
    <figure className="ts">
      <figcaption className="row between">
        <span><strong>Water area</strong> <span className="muted tiny">({unit}, within governing boundary · observed, not legal)</span></span>
        <button className="btn tiny ghost" onClick={() => setTable(!table)}>{table ? 'Chart' : 'Table'}</button>
      </figcaption>
      {table ? (
        <div className="scroll-x"><table className="data tiny">
          <thead><tr><th>Date</th><th>Water area</th><th>Valid fraction</th><th>Usable</th></tr></thead>
          <tbody>{ts.points.map((p) => <tr key={p.date + p.collection}><td>{p.date}</td><td>{fmtArea(p.water_area_m2)}</td><td>{(p.valid_fraction * 100).toFixed(0)}%</td><td>{p.usable ? 'yes' : 'no'}</td></tr>)}
            {gaps.map((g) => <tr key={g.month} className="muted"><td>{g.month}</td><td colSpan={3}>{g.status === 'NONE' ? 'no observation' : g.status === 'S1_ONLY' ? 'Sentinel-1 only' : 'no usable observation (cloud)'}</td></tr>)}</tbody>
        </table></div>
      ) : (
        <div className="ts-wrap">
          <svg ref={svg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Water area over ${ts.months.length} months; ${gaps.length} months without usable observation`}
            onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
            <defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <line x1="0" y1="0" x2="0" y2="6" stroke="#9e9e9e" strokeWidth="1.5" /></pattern></defs>
            {gaps.map((g) => {
              const a = x(g.month + '-01'), d = new Date(g.month + '-01'); d.setMonth(d.getMonth() + 1)
              return <rect key={g.month} x={a} y={M.t} width={x(d.getTime()) - a} height={H - M.t - M.b}
                fill={g.status === 'NONE' ? 'url(#hatch)' : '#eeeeee'} opacity={g.status === 'NONE' ? 0.6 : 0.8}><title>{g.month}: {g.status === 'NONE' ? 'no observation' : g.status === 'S1_ONLY' ? 'radar (Sentinel-1) only — no usable optical' : 'only cloudy observations'}</title></rect>
            })}
            {ticks.map((t) => <g key={t}><line x1={M.l} x2={W - M.r} y1={y(t)} y2={y(t)} stroke="#e6e6e6" />
              <text x={M.l - 6} y={y(t) + 3} textAnchor="end" className="axis">{fmtY(t)}</text></g>)}
            {ts.months.filter((_, i) => i % 3 === 0).map((m) => <text key={m.month} x={x(m.month + '-01')} y={H - M.b + 14} className="axis" textAnchor="start">{m.month}</text>)}
            <line x1={M.l} x2={W - M.r} y1={H - M.b} y2={H - M.b} stroke="#9e9e9e" />
            {firstSeen && <g><line x1={x(firstSeen)} x2={x(firstSeen)} y1={M.t} y2={H - M.b} stroke="#c2185b" strokeDasharray="4 3" strokeWidth={1.5} />
              <text x={x(firstSeen) + 4} y={M.t + 10} className="axis" fill="#c2185b">first seen</text></g>}
            <path d={path} fill="none" stroke={SERIES} strokeWidth={2} strokeLinejoin="round" />
            {pts.map((p, i) => p.usable
              ? <circle key={i} cx={x(p.date)} cy={y(p.water_area_m2!)} r={3.5} fill={SERIES} stroke="#fff" strokeWidth={1.5} />
              : <circle key={i} cx={x(p.date)} cy={y(p.water_area_m2!)} r={3.5} fill="#fff" stroke="#9e9e9e" strokeWidth={1.5} />)}
            {hp && <line x1={x(hp.date)} x2={x(hp.date)} y1={M.t} y2={H - M.b} stroke="#616161" strokeWidth={1} />}
            <text x={M.l} y={H - 4} className="axis">Hatched: no observation · grey: cloudy only · hollow: valid fraction &lt; {ts.min_valid_fraction}</text>
          </svg>
          {hp && (
            <div className="tooltip" style={{ left: `${(x(hp.date) / W) * 100}%` }}>
              <strong>{hp.date}</strong><br />{fmtArea(hp.water_area_m2)}<br />
              <span className="muted">valid {(hp.valid_fraction * 100).toFixed(0)}%{hp.usable ? '' : ' — not usable'}</span>
            </div>
          )}
        </div>
      )}
      {gaps.length > 0 && <p className="tiny muted">No usable optical observation: {gaps.map((g) => g.month + (g.status === 'S1_ONLY' ? ' (S1 only)' : '')).join(', ')}</p>}
      {s1n > 0 && <p className="tiny muted">Line shows Sentinel-2; {s1n} Sentinel-1 observations are listed in the table view.</p>}
    </figure>
  )
}
