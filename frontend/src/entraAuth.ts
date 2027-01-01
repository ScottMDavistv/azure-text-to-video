import {
  PublicClientApplication,
  InteractionRequiredAuthError,
  type AccountInfo,
  type AuthenticationResult,
} from '@azure/msal-browser'
import { createEntraAuth, getRedirectUri, type MsalClient } from './entraAuthCore.ts'

export const tenantId = '773e9051-c546-4b75-9432-90f4f8242660'
const apiClientId = 'a5a09b74-aead-455f-9de7-9b844c8a8465'

export { getRedirectUri }

export const apiScopes = [`api://${apiClientId}/access_as_user`]
// R184: the ledger writer (vr-ledger-writer) owner scope; admin-consented for this SPA (12-19 P1).
const ledgerWriterAppId = 'b84822b9-6591-453f-ab57-3732c37f0af0'
export const ledgerOwnerScopes = [`api://${ledgerWriterAppId}/Ledger.Owner`]

const auth = createEntraAuth({
  clientId: import.meta.env.VITE_ENTRA_SPA_CLIENT_ID?.trim() ?? '',
  tenantId,
  apiScopes,
  getOrigin: () => window.location.origin,
  createClient: (config) => new PublicClientApplication(config),
  isInteractionRequired: (error) => error instanceof InteractionRequiredAuthError,
})

export function isAuthConfigured(): boolean {
  return auth.isAuthConfigured()
}

export async function initializeAuth(): Promise<MsalClient> {
  return auth.initializeAuth()
}

export async function getSignedInAccount(): Promise<AccountInfo | null> {
  return auth.getSignedInAccount()
}

export async function signIn(): Promise<void> {
  return auth.signIn()
}

export async function signOut(): Promise<void> {
  return auth.signOut()
}

export async function acquireApiToken(interactive = true): Promise<AuthenticationResult | null> {
  return auth.acquireApiToken(interactive)
}

export async function acquireLedgerOwnerToken(interactive = true): Promise<AuthenticationResult> {
  return auth.acquireScopedToken(ledgerOwnerScopes, interactive)
}

/** R208 / R259: a new Microsoft sign-in for exactly one action. */
export async function signInAgain(scopes: string[]): Promise<AuthenticationResult> {
  return auth.signInAgain(scopes)
}
