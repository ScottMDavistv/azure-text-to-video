import { draftGuard } from './filmWork.mjs'
import { RELEASE } from './release'
import { useEffect, useRef, useState } from 'react'
import {
  getSignedInAccount, initializeAuth,
  isAuthConfigured, signIn, signOut,
} from './entraAuth'
import SecureStudio from './SecureStudio'
import { forgetProjects } from './studioProjectCache.mjs'
import './App.css'

const authenticatedJourneyEnabled = import.meta.env.VITE_ENABLE_AUTHENTICATED_JOURNEY === 'true'

const READY = 'Entra local sign-in is available; backend authorization is not verified.'

export default function App() {
  const configured = isAuthConfigured()
  const [accountName, setAccountName] = useState<string | null>(null)
  const [accountIdentity, setAccountIdentity] = useState<string | null>(null)
  const authTransition = useRef(false)
  const authEpoch = useRef(0)
  const drafts = useRef<ReturnType<typeof draftGuard> | null>(null)
  const [authMessage, setAuthMessage] = useState(
    configured ? READY :
      'Entra frontend registration is required for sign-in.',
  )
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!configured) return
    const guard = drafts.current = draftGuard({ storage: () => window.sessionStorage })
    let alive = true
    let checking = false
    async function syncIdentity() {
      if (checking || authTransition.current) return
      checking = true
      const epoch = authEpoch.current
      try {
        const account = await getSignedInAccount()
        if (!alive || authTransition.current || epoch !== authEpoch.current) return
        guard.saw(account?.homeAccountId ?? null)               // before any page of this account is shown
        setAccountIdentity(account?.homeAccountId ?? null)
        setAccountName(account?.name ?? account?.username ?? null)
      } catch {
        if (alive && !authTransition.current && epoch === authEpoch.current) {
          guard.saw(null)
          setAccountIdentity(null)
          setAccountName(null)
        }
      } finally { checking = false }
    }
    void initializeAuth().then(syncIdentity).catch(() => {
      if (alive) setAuthMessage('Sign-in initialization failed. Verify the SPA registration and redirect URI.')
    })
    // Detect MSAL account changes made outside the local header controls.
    const timer = window.setInterval(() => { void syncIdentity() }, 500)
    window.addEventListener('focus', syncIdentity)
    return () => {
      alive = false
      guard.close()
      window.clearInterval(timer)
      window.removeEventListener('focus', syncIdentity)
    }
  }, [configured])

  async function login() {
    authTransition.current = true
    authEpoch.current += 1
    setBusy(true)
    try {
      await signIn()
      const account = await getSignedInAccount()
      drafts.current?.saw(account?.homeAccountId ?? null)
      setAccountIdentity(account?.homeAccountId ?? null)
      setAccountName(account?.name ?? account?.username ?? null)
    } catch {
      setAuthMessage('Microsoft sign-in failed. Check the Entra registration.')
    } finally { authTransition.current = false; setBusy(false) }
  }
  async function logout() {
    forgetProjects(() => window.localStorage)
    drafts.current?.left()
    authTransition.current = true
    authEpoch.current += 1
    // Unmount SecureStudio and revoke any owned Blob URL before MSAL popup.
    setAccountIdentity(null)
    setAccountName(null)
    setBusy(true)
    try {
      await signOut()
      setAuthMessage('Signed out locally. Microsoft SSO session may remain active.')
    } catch { setAuthMessage('Microsoft sign-out failed. Session content cleared.') }
    finally { authTransition.current = false; setBusy(false) }
  }
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">◈ Video Render Tool<span className="brand-release">Release {RELEASE}</span></div>
        <div className="nav-label">Workspace</div>
        <p className="nav-item active studio-default">Studio</p>
        <nav id="studio-menu" aria-label="Studio" />
      </aside>
      <main className="workspace">
        <header className="topbar"><span className="eyebrow">Development workspace</span></header>
        <div className="heading-row">
          <div>
            <p className="eyebrow">VIDEO CREATION</p>
            <h1>Creative studio</h1>
            <p>Submit a project-owned job and retrieve private completed videos.</p>
          </div>
          <div className="auth-tools">
            {accountName ? <>
              <span className="muted">Signed in: {accountName}</span>
              <button className="secondary" disabled={busy} onClick={logout}>Sign out</button>
            </> : <button className="secondary" disabled={!configured || busy} onClick={login}>Sign in with Microsoft</button>}
          </div>
        </div>
        <p className="muted" role="status" data-default-note={authMessage === READY}>{authMessage}</p>
        {authenticatedJourneyEnabled ? <SecureStudio key={accountIdentity ?? "signed-out"} accountIdentity={accountIdentity} /> :
          <p>Authenticated Studio is not enabled for this environment.</p>}
      </main>
    </div>
  )
}
