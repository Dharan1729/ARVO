import { SEVERITY_COLORS, STATUS_GROUP, human } from '../util'

export function SeverityChip({ label }: { label: string | null }) {
  const l = label ?? 'UNRATED'
  return <span className="sev-chip" style={{ background: SEVERITY_COLORS[l] ?? SEVERITY_COLORS.UNRATED }} title={`Severity ${human(l)}`}>{l[0]}<span className="sr-only">{l}</span></span>
}
export function SeverityLabel({ label }: { label: string | null }) {
  const l = label ?? 'UNRATED'
  return <span className="sev-label"><span className="dot" style={{ background: SEVERITY_COLORS[l] }} />{human(l)}</span>
}
export function StatusBadge({ status }: { status: string }) {
  return <span className={`status-badge s-${STATUS_GROUP[status] ?? 'active'}`}>{human(status)}</span>
}
