// Release 5.5 (R161): the very first visit. The project list is read by itself right after the sign-in, without a window.
// Microsoft can then still ask for a permission, which only a press may open; and a sign-in that is a second old can
// fail once for no lasting reason. Both used to end as "could not be loaded", and the list came only on a second try.
import { wakingWait } from './studioProjectCache.mjs'

const QUICK = [1000, 2000, 4000]

/** What to do after the automatic read failed: {wait} read again by itself, {ask} a person must press, {} it failed.
 *  ``waking``: say that the server is starting. Reads only; a refusal by the server is never repeated. */
export function afterFirstRead(cause, tries) {
  if (cause?.name === 'InteractionRequiredAuthError') return { ask: true }
  const wait = wakingWait(cause, tries)
  if (wait !== null) return { wait, waking: true }
  const fromTheServer = Number.isInteger(cause?.status)
  return !fromTheServer && cause instanceof Error && cause.name !== 'AbortError' && tries < QUICK.length ? { wait: QUICK[tries], waking: false } : {}
}
