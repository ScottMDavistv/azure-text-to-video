// Release 5.4: the project list this account last saw in this browser, so the page is usable while the server wakes.
// Names and IDs only, for showing. It grants nothing: the server checks the owner on every request, and its own
// answer replaces this as soon as it arrives. Cleared at sign-out, and when the server refuses.
const PREFIX = 'vr.studio.projects.v1:'
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const MAX_AGE_MS = 30 * 24 * 3600 * 1000
const valid = p => p && typeof p.id === 'string' && UUID.test(p.id) && typeof p.name === 'string' && !!p.name.trim() && p.name.length <= 120

/** {projects, selected} or null. ``storage`` is a function: browser policy can block even reading the property. */
export function readProjects(storage, account, now = Date.now()) {
  try {
    const raw = account ? storage().getItem(PREFIX + account) : null
    if (!raw || raw.length > 30000) return null
    const saved = JSON.parse(raw)
    if (!Number.isSafeInteger(saved?.at) || saved.at > now || now - saved.at > MAX_AGE_MS || !Array.isArray(saved.projects) ||
        !saved.projects.length || saved.projects.length > 100 || !saved.projects.every(valid)) return null
    const projects = saved.projects.map(p => ({ id: p.id, name: p.name }))
    return { projects, selected: projects.some(p => p.id === saved.selected) ? saved.selected : '' }
  } catch {
    return null
  }
}

export function rememberProjects(storage, account, projects, selected, now = Date.now()) {
  try {
    if (!account) return
    if (!projects.length) { storage().removeItem(PREFIX + account); return }
    storage().setItem(PREFIX + account, JSON.stringify({ at: now, selected, projects: projects.map(p => ({ id: p.id, name: p.name })) }))
  } catch { /* the page works without it */ }
}

/** Every account's list: a shared computer keeps nothing after sign-out. */
export function forgetProjects(storage) {
  try {
    const s = storage()
    for (const key of Array.from({ length: s.length }, (_, i) => s.key(i))) if (key?.startsWith(PREFIX)) s.removeItem(key)
  } catch { /* nothing could have been kept */ }
}

/** 5.5 (R238): a first read that fails because the server is still starting is read again by itself, for about three
 *  minutes. Milliseconds to wait, or null: this is an error, or it took too long. Reads only. */
export function wakingWait(cause, tries) {
  const status = cause?.status ?? (cause instanceof TypeError ? 0 : null)
  return [0, 502, 503, 504].includes(status) && tries < 20 ? [2000, 4000, 6000][tries] ?? 10000 : null
}
