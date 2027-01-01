// R91 demo only: stands in for Microsoft sign-in through a Vite alias. Never part of the production build.
// Its tokens come from the demo server on this computer and are worthless anywhere else.
const account = { homeAccountId: 'demo-owner', name: 'Demo owner', username: 'demo@example.test' }
let current = null
// The demo's clock runs fast while a build is being made; the page follows it, or it would refuse every later quote.
const real = Date.now.bind(Date)
let ahead = 0
Date.now = () => real() + ahead
async function followClock() {
  try {
    const answer = await fetch('/projects/demo-time')
    if (answer.ok) ahead = Date.parse((await answer.json()).now) - real()
  } catch { /* the next try follows it */ }
}
setInterval(followClock, 1000)
export function isAuthConfigured() { return true }
export async function initializeAuth() { return {} }
export async function getSignedInAccount() { return current }
export async function signIn() { await followClock(); current = account }
export async function signOut() { current = null }
export async function acquireApiToken(interactive = true) {
  if (!current) throw new Error('Sign in first')
  // 5.5 (R161): a very first visit, as r55-first-visit.browser.py sets it: Microsoft wants one press, or stumbles twice
  if (globalThis.demoFirst === 'ask' && !interactive) throw Object.assign(new Error('consent_required'), { name: 'InteractionRequiredAuthError' })
  if (globalThis.demoFirst === 'ask') globalThis.demoFirst = ''
  if (globalThis.demoFirst > 0) { globalThis.demoFirst--; throw Object.assign(new Error('monitor_window_timeout'), { name: 'BrowserAuthError' }) }
  return { accessToken: 'fixture-owner' }
}
export async function acquireLedgerOwnerToken() {
  if (!current) throw new Error('Sign in first')
  const answer = await fetch('/projects/demo-owner-token', { method: 'POST' })
  if (!answer.ok) throw new Error('The demo sign-in did not answer')
  return { accessToken: (await answer.json()).token }
}
export const apiScopes = ['demo'], ledgerOwnerScopes = ['demo-owner']
/** 5.5 (R259): the demo server counts every new sign-in; each one is good for one check. */
export async function signInAgain() {
  if (!current) throw new Error('Sign in first')
  await fetch('/projects/demo-sign-in-again', { method: 'POST' })
  return { account: current, accessToken: 'fixture-owner', fromCache: false }
}
