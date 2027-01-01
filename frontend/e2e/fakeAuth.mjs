// Browser-only MSAL replacement for deterministic account-switch regression.
// Used exclusively by the e2e Vite alias; not bundled in the production build.
export function isAuthConfigured() { return true }
export async function initializeAuth() { return {} }
export async function getSignedInAccount() {
  // Re-review 3, R4-04: the harness can hold the account lookup open.
  // Optional __raceGateWhen() limits the hold to calls made after some event.
  if (window.__raceAccountGate && (!window.__raceGateWhen || window.__raceGateWhen())) {
    window.__raceAccountWaiting = true
    await window.__raceAccountGate
    window.__raceAccountWaiting = false
  }
  return window.__raceAccount ?? null
}
export async function signIn() {
  window.__raceAccount = { homeAccountId: 'account-A', name: 'Account A', username: 'a@example.test' }
}
export async function signOut() { window.__raceAccount = null }
export async function acquireApiToken() {
  // Token acquisition is never held by the harness's account gate.
  const account = window.__raceAccount ?? null
  if (!account) throw new Error('Authentication session changed')
  return { accessToken: 'offline-mocked-' + account.homeAccountId }
}
export async function acquireLedgerOwnerToken() {
  // SecureStudio imports it; no browser fixture may ever ask for owner approval.
  throw new Error('The ledger owner sign-in must not run in this fixture')
}
// 5.5 (R205, R259): named by Studio, used by none of these tests
export const apiScopes = ['test'], ledgerOwnerScopes = ['test-owner']
export async function signInAgain() { throw new Error('not part of this test') }
