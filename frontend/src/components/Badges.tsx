import { SEVERITY_COLORS, STATUS_GROUP, human } from '../util'

const sev = (label: string | null) => (label ?? 'UNRATED').toUpperCase()

export function SeverityChip({ label, reverted }: { label: string | null; reverted?: boolean }) {
  const l = sev(label)
  return <span className={`sev-chip${reverted ? ' reverted' : ''}`} style={{ background: SEVERITY_COLORS[l] ?? SEVERITY_COLORS.UNRATED }}
    title={`Severity ${human(l)}${reverted ? ' (reverted)' : ''}`}>{l[0]}<span className="sr-only">{l}</span></span>
}
export function SeverityLabel({ label }: { label: string | null }) {
  const l = sev(label)
  return <span className="sev-label"><span className="dot" style={{ background: SEVERITY_COLORS[l] ?? SEVERITY_COLORS.UNRATED }} />{human(l)}</span>
}
export function StatusBadge({ status }: { status: string }) {
  return <span className={`status-badge s-${STATUS_GROUP[status] ?? 'active'}`}>{human(status)}</span>
}
/** Change engine says the change is no longer seen (candidate_state TRANSIENT). The case status is unchanged. */
export function RevertedTag({ long }: { long?: boolean }) {
  return <span className="tag reverted" title="The latest satellite observations no longer show this change (likely false or temporary). The case status is unchanged until an officer closes it.">
    {long ? 'Reverted: change no longer seen' : 'Reverted'}</span>
}
