// R91 demo only: stands in for Microsoft sign-in through a Vite alias. Never part of the production build.
// Its tokens come from the demo server on this computer and are worthless anywhere else.
const account = { homeAccountId: 'demo-owner', name: 'Demo owner', username: 'demo@example.test' }
let current = null
export function isAuthConfigured() { return true }
export async function initializeAuth() { return {} }
export async function getSignedInAccount() { return current }
export async function signIn() { current = account }
export async function signOut() { current = null }
export async function acquireApiToken() {
  if (!current) throw new Error('Sign in first')
  return { accessToken: 'fixture-owner' }
}
export async function acquireLedgerOwnerToken() {
  if (!current) throw new Error('Sign in first')
  const answer = await fetch('/projects/demo-owner-token', { method: 'POST' })
  if (!answer.ok) throw new Error('The demo sign-in did not answer')
  return { accessToken: (await answer.json()).token }
}
