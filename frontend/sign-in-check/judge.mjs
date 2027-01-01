// R208: what a Microsoft token says about the sign-in. Pure, so it can be tested; it never keeps or returns a token.

/** The few facts needed, from one access token. Nothing that names a person, and never the token itself. */
export function facts(token) {
  const part = typeof token === 'string' ? token.split('.')[1] : undefined
  if (!part) throw new Error('not a readable token')
  const bytes = Uint8Array.from(atob(part.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0))
  const claims = JSON.parse(new TextDecoder().decode(bytes))
  return {
    version: typeof claims.ver === 'string' ? claims.ver : 'missing',
    issuedAt: Number.isInteger(claims.iat) ? claims.iat : null,
    signInTime: Number.isInteger(claims.auth_time) ? claims.auth_time : null,
    signInTimeKind: claims.auth_time === undefined ? 'missing' : Number.isInteger(claims.auth_time) ? 'whole number' : 'other',
    problems: [
      ['ver', claims.ver, typeof claims.ver === 'string'],
      ['iat', claims.iat, Number.isInteger(claims.iat)],
      ['auth_time', claims.auth_time, Number.isInteger(claims.auth_time)],
      ['amr', claims.amr, Array.isArray(claims.amr) && claims.amr.length > 0 && claims.amr.every((m) => typeof m === 'string' && m)],
    ].filter(([, , good]) => !good).map(([name, value]) => `${name} ${value === undefined ? 'missing' : 'malformed'}`),
    methods: claims.amr === undefined ? null : Array.isArray(claims.amr) ? claims.amr.filter((m) => /^[a-z0-9_]{1,20}$/.test(m)) : [],
  }
}

/** Each point that must hold for one API. ``before``: after the first sign-in; ``renewed``: a silent new token;
 *  ``again``: after "Sign in again", whose button was pressed at ``pressedAt`` (seconds). */
export function judge({ before, renewed, again, pressedAt }) {
  const all = [before, renewed, again]
  return [
    ['Nothing in any token is missing or malformed', all.every((f) => Array.isArray(f.problems) && f.problems.length === 0)],
    ['Every token is of version 2.0', all.every((f) => f.version === '2.0')],
    ['The sign-in time is in every token, as a whole number', all.every((f) => f.signInTimeKind === 'whole number')],
    ['The sign-in methods are in every token', all.every((f) => f.methods !== null)],
    ['A second factor is reported after the new sign-in', again.methods?.includes('mfa') === true],
    ['A silent new token keeps the old sign-in time', before.signInTime !== null && renewed.signInTime === before.signInTime
      && renewed.issuedAt !== null && before.issuedAt !== null && renewed.issuedAt > before.issuedAt],
    ['The new sign-in has a new time, after the button was pressed', before.signInTime !== null && again.signInTime !== null
      && again.signInTime > before.signInTime && again.signInTime >= Math.floor(pressedAt) - 5],
  ].map(([text, ok]) => ({ text, ok }))
}

/** Whether all of it is proven, with what ADMIN saw: Microsoft asked for the second factor in that very sign-in. */
export function verdict(points, sawSecondFactor) {
  return points.length > 0 && points.every((p) => p.ok === true) && sawSecondFactor === true ? 'PASS' : 'HOLD'
}
