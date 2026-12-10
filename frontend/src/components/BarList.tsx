import { useState } from 'react'

/** Horizontal bar list (single series): magnitude by category, direct value labels, hover detail. */
export default function BarList({ rows, color = '#2a78d6', unit = '', detail }: {
  rows: { label: string; value: number }[]; color?: string; unit?: string; detail?: (label: string) => string
}) {
  const [hover, setHover] = useState<string | null>(null)
  const max = Math.max(1, ...rows.map((r) => r.value))
  if (!rows.length) return <p className="tiny muted">No data.</p>
  return (
    <ul className="barlist">
      {rows.map((r) => (
        <li key={r.label} onMouseEnter={() => setHover(r.label)} onMouseLeave={() => setHover(null)} className={hover === r.label ? 'hover' : ''}>
          <span className="bl-label" title={r.label}>{r.label}</span>
          <span className="bl-track"><span className="bl-bar" style={{ width: `${(r.value / max) * 100}%`, background: color }} /></span>
          <span className="bl-val">{r.value.toLocaleString('en-IN')}{unit}</span>
          {hover === r.label && detail && <span className="bl-tip" role="tooltip">{detail(r.label)}</span>}
        </li>
      ))}
    </ul>
  )
}
