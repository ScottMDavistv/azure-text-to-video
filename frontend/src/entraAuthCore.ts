/**
 * Dependency-injected MSAL popup flow (L-6, Issue #62).
 *
 * Holds the sign-in, consent/token, sign-out and error-cleanup behaviour so
 * it can be exercised with a mocked MSAL client under `node --test`. Only
 * MSAL *types* are imported here; `entraAuth.ts` supplies the real
 * PublicClientApplication and InteractionRequiredAuthError.
 */
import type {
  AccountInfo,
  AuthenticationResult,
  Configuration,
  IPublicClientApplication,
} from '@azure/msal-browser'

export const LOCALHOST_REDIRECT = 'http://localhost:5173'
const LOOPBACK_ALIAS = 'http://127.0.0.1:5173'
/**
 * 4.3 temporary owner-only Studio entry (read-only gateway). Accepted only as
 * an exact origin match; it works only once Entra lists it as a SPA redirect.
 */
export const STUDIO_OWNER_V43_ORIGIN =
  'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
const CLIENT_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** Only use origins explicitly registered with the Entra SPA. */
export function getRedirectUri(origin: string): string {
  if (origin === LOCALHOST_REDIRECT || origin === LOOPBACK_ALIAS) {
    return LOCALHOST_REDIRECT
  }
  if (origin === STUDIO_OWNER_V43_ORIGIN) return STUDIO_OWNER_V43_ORIGIN
  throw new Error('Unregistered frontend origin; check the Entra SPA redirect URI')
}

export function isValidClientId(clientId: string): boolean {
  return CLIENT_ID_PATTERN.test(clientId)
}

export type MsalClient = Pick<
  IPublicClientApplication,
  | 'initialize'
  | 'getActiveAccount'
  | 'getAllAccounts'
  | 'setActiveAccount'
  | 'loginPopup'
  | 'logoutPopup'
  | 'acquireTokenSilent'
  | 'acquireTokenPopup'
  | 'clearCache'
>

export interface EntraAuthOptions {
  clientId: string
  tenantId: string
  apiScopes: string[]
  getOrigin: () => string
  createClient: (config: Configuration) => MsalClient
  isInteractionRequired: (error: unknown) => boolean
}

export function buildMsalConfig(clientId: string, tenantId: string, origin: string): Configuration {
  const redirectUri = getRedirectUri(origin)
  return {
    auth: {
      clientId,
      authority: `https://login.microsoftonline.com/${tenantId}`,
      redirectUri,
      postLogoutRedirectUri: redirectUri,
      navigateToLoginRequestUrl: false,
    },
    // Tokens and accounts stay in memory only; nothing persists in
    // sessionStorage/localStorage or cookies after the tab closes.
    cache: { cacheLocation: 'memoryStorage', storeAuthStateInCookie: false },
  }
}

export function createEntraAuth(options: EntraAuthOptions) {
  const clientId = options.clientId.trim()
  let initialization: Promise<MsalClient> | null = null

  function isAuthConfigured(): boolean {
    return isValidClientId(clientId)
  }

  function initializeAuth(): Promise<MsalClient> {
    if (!isAuthConfigured()) {
      return Promise.reject(new Error('The local Entra SPA client ID is not configured'))
    }
    if (!initialization) {
      let client: MsalClient
      try {
        client = options.createClient(
          buildMsalConfig(clientId, options.tenantId, options.getOrigin()),
        )
      } catch (error) {
        return Promise.reject(error)
      }
      const pending = client.initialize().then(() => client)
      initialization = pending
      // A failed initialization must not be cached; the next attempt retries.
      pending.catch(() => {
        if (initialization === pending) initialization = null
      })
    }
    return initialization
  }

  async function getSignedInAccount(): Promise<AccountInfo | null> {
    const auth = await initializeAuth()
    return auth.getActiveAccount() ?? auth.getAllAccounts()[0] ?? null
  }

  async function signIn(): Promise<void> {
    const auth = await initializeAuth()
    // On popup failure nothing is marked active; the error propagates.
    const result = await auth.loginPopup({ scopes: options.apiScopes })
    if (result.account) auth.setActiveAccount(result.account)
  }

  async function signOut(): Promise<void> {
    const auth = await initializeAuth()
    const account = await getSignedInAccount()
    try {
      await auth.logoutPopup({ account: account ?? undefined })
    } catch (error) {
      // Fail safe: never leave a signed-in account or cached tokens in
      // memory after the user asked to sign out, even if the popup failed.
      auth.setActiveAccount(null)
      try {
        await auth.clearCache({ account: account ?? undefined })
      } catch {
        // Preserve the original sign-out error.
      }
      throw error
    }
    auth.setActiveAccount(null)
  }

  async function acquireApiToken(interactive = true): Promise<AuthenticationResult> {
    const auth = await initializeAuth()
    const account = await getSignedInAccount()
    if (!account) throw new Error('Sign in with Microsoft before requesting API permission')
    try {
      return await auth.acquireTokenSilent({ account, scopes: options.apiScopes })
    } catch (error) {
      if (options.isInteractionRequired(error)) {
        if (!interactive) throw error
        // Consent or re-authentication: interactive popup only, never redirect.
        return await auth.acquireTokenPopup({ account, scopes: options.apiScopes })
      }
      throw error
    }
  }

  // R184: a token for another resource (the ledger writer's Ledger.Owner scope). Same rules: the
  // signed-in account only, silent first, popup only on interaction-required, never a redirect.
  async function acquireScopedToken(scopes: string[], interactive = true): Promise<AuthenticationResult> {
    if (!Array.isArray(scopes) || scopes.length !== 1 || typeof scopes[0] !== 'string' || !scopes[0]) {
      throw new Error('One scope is required')
    }
    const auth = await initializeAuth()
    const account = await getSignedInAccount()
    if (!account) throw new Error('Sign in with Microsoft before requesting API permission')
    try {
      // 12-22: the ledger accepts an owner token only if it was ISSUED in the last 5 minutes and never used
      // before (owner_token_stale / owner_token_used). A cached token can be an hour old, so always ask
      // Entra for a new one (refresh token; no prompt unless Entra needs interaction).
      return await auth.acquireTokenSilent({ account, scopes, forceRefresh: true })
    } catch (error) {
      if (options.isInteractionRequired(error)) {
        if (!interactive) throw error
        return await auth.acquireTokenPopup({ account, scopes })
      }
      throw error
    }
  }

  // R208 / R259: a NEW sign-in for one action, every time. Never silent and never the cache: Microsoft's page opens and
  // asks again (prompt=login). This only asks; the server decides from the token's own sign-in time and second factor.
  // Call it directly from the click, with everything else already loaded, or the browser may block the window.
  async function signInAgain(scopes: string[]): Promise<AuthenticationResult> {
    if (!Array.isArray(scopes) || scopes.length !== 1 || typeof scopes[0] !== 'string' || !scopes[0]) {
      throw new Error('One scope is required')
    }
    const auth = await initializeAuth()
    const account = await getSignedInAccount()
    if (!account) throw new Error('Sign in with Microsoft before requesting API permission')
    const result = await auth.acquireTokenPopup({ account, scopes, prompt: 'login' })
    if (result.account?.homeAccountId !== account.homeAccountId || result.fromCache !== false) {
      throw new Error('Sign in again with the same account')
    }
    return result
  }

  return { isAuthConfigured, initializeAuth, getSignedInAccount, signIn, signOut, acquireApiToken, acquireScopedToken, signInAgain }
}
