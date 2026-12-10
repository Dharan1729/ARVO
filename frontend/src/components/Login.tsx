import { useState, type FormEvent } from 'react'
import { login, type User } from '../api'

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [username, setU] = useState('')
  const [password, setP] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null)
    try { onLogin(await login(username, password)) } catch (ex) { setErr((ex as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="login-wrap">
      <form className="login card" onSubmit={submit} aria-labelledby="login-title">
        <h1 id="login-title"><img src="/favicon.svg" alt="" width={28} height={28} /> Lake &amp; Land Watch</h1>
        <p className="muted">Protected waterbody change surveillance — Telangana</p>
        <label>Username<input autoFocus autoComplete="username" value={username} onChange={(e) => setU(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setP(e.target.value)} required /></label>
        {err && <div className="error" role="alert">{err}</div>}
        <button className="btn primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <p className="tiny muted">Authorised officials only. All actions are recorded in a tamper-evident audit log.</p>
      </form>
    </div>
  )
}
