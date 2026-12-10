import { useCallback, useEffect, useState } from 'react'
import { api, bootstrapSession, hasToken, logout, setUnauthorizedHandler, type User } from './api'
import { go, useRoute } from './router'
import Login from './components/Login'
import Workspace from './components/Workspace'
import AssetPage from './components/AssetPage'
import SeniorDashboard from './components/SeniorDashboard'
import ReportsPage from './components/ReportsPage'
import AuditView from './components/AuditView'
import ReviewQueue, { canReviewLinks } from './components/LinkReview'
import { DISCLAIMER } from './config'

export default function App() {
  const [user, setUser] = useState<User | null>(null)
  const [checking, setChecking] = useState(true)
  const route = useRoute()

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null))
    // A tab with a token uses it; a new tab/bookmark exchanges the session cookie for its own token (QA M7), so the
    // first write works instead of logging the user out.
    const boot = hasToken()
      ? api.get<User>('/me').catch(() => bootstrapSession())
      : bootstrapSession()
    boot.then(setUser).catch(() => setUser(null)).finally(() => setChecking(false))
  }, [])

  const signOut = useCallback(async () => { await logout(); setUser(null) }, [])

  if (checking) return <div className="center muted">Loading…</div>
  if (!user) return <Login onLogin={setUser} />

  const canAudit = user.roles.includes('AUDITOR') || user.roles.includes('ADMIN')
  const page = route[0]
  const nav = [
    ['queue', 'Alert queue & map'], ['dashboard', 'Overview'], ['reports', 'Monthly report'],
    ...(canReviewLinks(user) ? [['review', 'Registry review']] : []),
    ...(canAudit ? [['audit', 'Audit trail']] : []),
  ]
  return (
    <div className="app">
      <header className="topnav">
        <a className="brand" href="#/queue" aria-label="Lake and Land Watch home">
          <img src="/favicon.svg" alt="" width={22} height={22} /> Lake &amp; Land Watch
        </a>
        <nav aria-label="Main">
          {nav.map(([id, label]) => (
            <a key={id} href={`#/${id}`} className={page === id || (id === 'queue' && page === 'alert') ? 'active' : ''}>{label}</a>
          ))}
        </nav>
        <div className="userbox">
          <span title={user.jurisdictions.join(', ') || 'Statewide'}>
            <strong>{user.name ?? user.username}</strong> · {user.roles.map((r) => r.replace(/_/g, ' ').toLowerCase()).join(', ')}
            {' · '}{user.statewide ? 'statewide' : user.jurisdictions.join(', ') || 'no jurisdiction'}
          </span>
          <button className="btn small ghost" onClick={signOut}>Sign out</button>
        </div>
      </header>
      <div className="disclaimer-strip" role="note">⚠ {DISCLAIMER} Alerts are screening signals from satellite imagery and require verification.</div>
      <main className="page">
        {(page === 'queue' || page === 'alert') && <Workspace user={user} selected={page === 'alert' ? route[1] : undefined} />}
        {page === 'asset' && route[1] && <AssetPage code={route[1]} user={user} />}
        {page === 'review' && (canReviewLinks(user) ? <ReviewQueue user={user} /> : <p className="pad">Not permitted.</p>)}
        {page === 'dashboard' && <SeniorDashboard />}
        {page === 'reports' && <ReportsPage />}
        {page === 'audit' && (canAudit ? <AuditView /> : <p className="pad">Not permitted.</p>)}
        {!['queue', 'alert', 'asset', 'dashboard', 'reports', 'audit', 'review'].includes(page) && (
          <p className="pad">Unknown page. <button className="btn small" onClick={() => go('queue')}>Go to queue</button></p>
        )}
      </main>
    </div>
  )
}
