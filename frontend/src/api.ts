import { API_BASE } from './config'

const TOKEN_KEY = 'llw.token'
let token: string | null = sessionStorage.getItem(TOKEN_KEY)
let onUnauthorized: () => void = () => {}

export function setUnauthorizedHandler(fn: () => void) { onUnauthorized = fn }
export function hasToken() { return !!token }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}

async function request<T>(method: string, path: string, body?: unknown, isForm = false, signal?: AbortSignal,
  extraHeaders?: Record<string, string>): Promise<T> {
  const headers: Record<string, string> = { ...(extraHeaders ?? {}) }
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined && !isForm) headers['Content-Type'] = 'application/json'
  const res = await fetch(API_BASE + path, {
    method, headers, credentials: 'same-origin', signal,
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  })
  if (res.status === 401 && path !== '/auth/login' && path !== '/auth/session') { logoutLocal(); onUnauthorized() }
  if (!res.ok) {
    let msg = res.statusText
    try {
      const j = await res.json()
      msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* not json */ }
    throw new ApiError(res.status, msg)
  }
  const ct = res.headers.get('content-type') ?? ''
  return (ct.includes('json') ? res.json() : res.text()) as Promise<T>
}

type Params = Record<string, string | number | boolean | undefined | null>
export const qs = (params?: Params) => params ? new URLSearchParams(
  Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '').map(([k, v]) => [k, String(v)]),
).toString() : ''

export const isAbort = (e: unknown) => (e as { name?: string })?.name === 'AbortError'

export const api = {
  /** GET; pass an AbortSignal so a newer request can cancel an older one (latest request wins). */
  get: <T>(path: string, params?: Params, signal?: AbortSignal) => {
    const q = qs(params)
    return request<T>('GET', path + (q ? `?${q}` : ''), undefined, false, signal)
  },
  post: <T>(path: string, body: unknown) => request<T>('POST', path, body),
  postForm: <T>(path: string, form: FormData) => request<T>('POST', path, form, true),
}

export async function login(username: string, password: string) {
  const r = await request<{ access_token: string; user: User }>('POST', '/auth/login', { username, password })
  token = r.access_token
  sessionStorage.setItem(TOKEN_KEY, token)
  return r.user
}

/** New tab / bookmark: no bearer token in this tab's sessionStorage yet. Exchange the HttpOnly session cookie for a
 *  fresh token (GET /auth/session, custom header ⇒ CORS preflight for any other origin). Returns null if signed out. */
export async function bootstrapSession(): Promise<User | null> {
  try {
    const r = await request<{ access_token: string; user: User }>('GET', '/auth/session', undefined, false, undefined,
      { 'X-LLW-Session': '1' })
    token = r.access_token
    sessionStorage.setItem(TOKEN_KEY, token)
    return r.user
  } catch { return null }
}

function logoutLocal() { token = null; sessionStorage.removeItem(TOKEN_KEY) }
export async function logout() {
  try { await request('POST', '/auth/logout') } catch { /* ignore */ }
  logoutLocal()
}

/** URL for <img>/<a> to an API resource: relies on the HttpOnly session cookie (GET only). */
export const url = (path: string) => API_BASE + path

export async function download(path: string, filename: string) {
  const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {}
  const res = await fetch(API_BASE + path, { headers })
  if (!res.ok) throw new ApiError(res.status, res.statusText)
  const blob = await res.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 5000)
  return res.headers.get('X-Verification-Code')
}

// ---------------------------------------------------------------- types
export interface User {
  username: string; name: string | null; roles: string[]; jurisdictions: string[]; statewide: boolean
  designation?: string | null; department?: string | null
}
export interface AlertRow {
  alert_code: string; status: string; severity_label: string | null; severity: number | null
  confidence: number | null; area_m2: number | null; change_type: string | null; zone: string | null
  monitoring_month: string; first_seen: string | null; provisional: boolean; assignee: string | null
  age_days: number; asset_code: string; asset_name: string | null; district: string | null; mandal: string | null
  lon: number; lat: number; due_at: string | null
  candidate_state: string | null; reverted: boolean; inside_m2: number | null
}
export interface Page<T> { total: number; limit: number; offset: number; items: T[] }
export interface Boundary {
  boundary_id: number; btype: string; legal_status: string; area_m2: number | null; is_governing?: boolean
  is_derived?: boolean; derivation_rule: string | null; positional_accuracy_m: number | null
  capture_method: string | null; geometry: GeoJSON.Geometry
  provenance?: Record<string, string | null>; legal_instrument?: Record<string, string | null> | null
  publisher?: string | null; source_id?: string | null; native_id?: string | null; authority_level?: string | null
  retrieved_at?: string | null; instrument_kind?: string | null; instrument_reference?: string | null
  issued_by?: string | null; issued_on?: string | null; valid_from?: string; valid_to?: string | null; current?: boolean
}
export interface Evidence {
  evidence_id: string; kind: string; url: string | null; sha256: string; obs_date: string | null
  collection: string | null; captured_at: string | null; meta: Record<string, unknown> | null
}
export interface Transition { from_status: string | null; to_status: string; reason_code: string | null; comment: string | null; actor: string; at: string }
export interface AlertPackage {
  alert_code: string; status: string; severity_label: string | null; severity: number | null; confidence: number | null
  change_type: string | null; zone: string | null; area_m2: number | null; monitoring_month: string
  first_seen: string | null; provisional: boolean; summary: string | null; reverted?: boolean; confirmed?: boolean | null; assignee: string | null; due_at: string | null
  candidate_state?: string | null; inside_m2?: number | null; current_area_m2?: number | null
  created_at: string; merged_into: string | null; geometry: GeoJSON.Geometry; centroid: { lon: number; lat: number }
  zone_areas: Record<string, number> | null
  zone_areas_computed: Record<string, number | null>
  persistence: { first_seen: string | null; last_seen: string | null; n_obs_supporting: number | null; n_obs_contradicting: number | null; supporting_obs: string[]; provisional: boolean }
  asset: { asset_code: string; kind: string; primary_name: string | null; name_te: string | null; district_name: string | null; mandal_name: string | null; village_name: string | null; governing_reason: string | null; identifiers: { scheme: string; value: string }[] }
  governing_boundary: Boundary | null; buffer_boundary: Boundary | null
  candidates: Record<string, unknown>[]; evidence: Evidence[]; transitions: Transition[]
  reviews: { review_id: string; reviewer: string; stage: string; is_real_change: boolean | null; decision: string | null; comment: string | null; at: string }[]
  inspections: { inspection_id: string; inspector: string; visited_at: string; finding: string | null; notes: string | null; lon: number; lat: number; photos: Evidence[] }[]
  provenance: { runs: Record<string, string | null>[]; engine_key?: string | null; track_key?: string | null
    models?: { model_version_id: string; name: string; task: string; architecture: string | null; artifact_sha256: string | null; approved_by: string | null; n_products: number; first_product: string | null; last_product: string | null }[] }
  allowed_transitions: { to: string; requires_reason: boolean; label: string }[]
  disclaimer: string
}
export interface TimeSeries {
  asset_code: string; min_valid_fraction: number; start: string
  points: { date: string; collection: string; valid_fraction: number; water_area_m2: number | null; class_fractions: Record<string, number> | null; usable: boolean }[]
  months: { month: string; n_obs: number; n_usable: number; status: 'OBSERVED' | 'PARTIAL' | 'S1_ONLY' | 'NONE'; status_source?: string }[]
  no_usable_observation_months: string[]
}
export interface Lifecycle {
  transitions: Record<string, { to: string; roles: string[]; requires_reason: boolean; label: string }[]>
  dismiss_reasons: string[]; resolved_statuses: string[]; severity_order: string[]
}
