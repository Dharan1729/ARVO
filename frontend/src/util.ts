export const SEVERITY_COLORS: Record<string, string> = {
  HIGH: '#c62828', MEDIUM: '#e65100', LOW: '#b28704', INFO: '#607d8b', UNRATED: '#757575',
}
export const STATUS_GROUP: Record<string, 'new' | 'active' | 'field' | 'decided' | 'closed'> = {
  NEW: 'new', REOPENED: 'new', TRIAGED: 'active', NEEDS_HIRES: 'active', ASSIGNED_FIELD: 'field',
  FIELD_VERIFIED: 'field', SUSPECTED_ENCROACHMENT: 'decided', REFERRED: 'decided', ACTION_RECORDED: 'decided',
  NO_ENCROACHMENT: 'closed', AUTHORISED_WORK: 'closed', DISMISSED: 'closed', MERGED: 'closed', CLOSED: 'closed',
}
export const ALL_STATUSES = Object.keys(STATUS_GROUP)
export const human = (s: string | null | undefined) => (s ?? '—').replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase())
export const fmtArea = (m2: number | null | undefined) =>
  m2 == null ? '—' : m2 >= 10000 ? `${(m2 / 10000).toFixed(2)} ha` : `${Math.round(m2).toLocaleString('en-IN')} m²`
export const fmtNum = (n: number | null | undefined, d = 2) => (n == null ? '—' : n.toFixed(d))
export const fmtDate = (s: string | null | undefined) => (s ? s.slice(0, 10) : '—')
export const fmtDateTime = (s: string | null | undefined) => (s ? new Date(s).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : '—')
export function lastFullMonth(): string {
  const d = new Date(); d.setDate(1); d.setMonth(d.getMonth() - 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}
export function recentMonths(n = 18): string[] {
  const out: string[] = []; const d = new Date(); d.setDate(1)
  for (let i = 0; i < n; i++) { out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`); d.setMonth(d.getMonth() - 1) }
  return out
}
