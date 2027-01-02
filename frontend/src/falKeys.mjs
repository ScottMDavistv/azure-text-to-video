// R205 to R212, R244: the Fal keys page without its picture: what is asked, what is said, and how a pasted key is treated.
// A pasted key leaves the browser only encrypted for the key service, and only after Fal's own list has confirmed it.
// It is never stored, logged, shown again or put into an error.

export const PURPOSES = ['render', 'billing', 'requests', 'clip']
export const KEYS = {
  render: { name: 'Render key', about: 'Sends each shot to Fal. The only key that can spend money.', model: true },
  billing: { name: 'Billing key', about: 'Reads the balance, the charges and Fal’s list of keys.' },
  requests: { name: 'Requests key', about: 'Reads the list of requests, to match each one with its charge.' },
  clip: { name: 'Clip key', about: 'Reads a finished shot, so that it can be saved in our storage.' },
}
export const WORDS = {
  key_not_from_account: 'This key is not from the app’s Fal account.',
  key_wrong_rights: 'This key has other rights than the ones approved for it. In Fal, clear all rights and select only the approved ones.',
  key_without_end_date: 'This key has no end date. Make a new one with an end date.',
  key_lasts_too_long: 'A render key may last 30 days at most. Make a new one with an earlier end date.',
  key_ends_too_soon: 'This key ends too soon. Make a new one that lasts longer.',
  key_already_in_use: 'This key is already in use here. Make a new one in Fal.',
  key_other_end_date: 'Fal shows another end date for this key than the one you gave. It was not taken into use. Paste it again with the date that Fal shows.',
  key_checks_itself: 'The billing key in use has ended or was refused by Fal. Give the end date that Fal shows for the new one, and paste it again.',
  key_rights_unknown: 'The approved rights for this key could not be read. Nothing was saved.',
  keys_not_started: 'The Fal keys page is not set up yet.',
  keys_not_adopted: 'The first set-up is not finished yet. Every job must have loaded its key, and Fal must have confirmed all four. Studio does this by itself; look at the list below.',
  keys_not_handed_over: 'One step of the set-up is left: the install’s receipt. See “Last step of the set-up” on this page.',
  keys_handed_over: 'The set-up is finished already.',
  key_job_unknown: 'A run that is not one of the approved jobs asked for this key. It did not get it.',
  key_run_record: 'This is not Azure’s whole answer about that run, or its times do not fit. Copy the whole answer again. Nothing was changed.',
  key_run_other: 'This answer is about another run than the ones named here. Nothing was changed.',
  key_run_not_over: 'Azure says that this run is not over. Wait, then ask Azure again. Nothing was changed.',
  keys_started: 'The Fal keys page is already set up.',
  activation_missing: 'No render key is turned on. Turn one on in the ledger setup first.',
  activation_mismatch: 'The render key in use is another one than the install wrote down. Nothing was changed.',
  keys_mismatch: 'The keys in use are others than the approved ones. Nothing was changed.',
  key_check_stale: 'The check is more than ten minutes old. Paste the key again.',
  key_permit_stale: 'The permission to save has run out. Paste the key again.',
  key_change_unfinished: 'Another key change is not finished yet. Look at the list below.',
  key_version_changed: 'The key in use has changed since you opened this page. Nothing was saved.',
  key_version_missing: 'No key is in use for this purpose.',
  key_in_use: 'This key is in use, so it cannot be discarded.',
  key_save_open: 'This save cannot be ended yet. Studio must have looked for it at least three times and for an hour.',
  key_unreadable: 'The text is not a Fal key. Copy it again in Fal.',
  key_not_the_checked_one: 'This is not the key that was checked. Nothing was saved.',
  vault_refused: 'The vault refused the key. Nothing was saved.',
  key_service_unavailable: 'The key service did not answer. Nothing was saved. Wait a minute, then paste the key again.',
  key_outcome_unknown: 'The answer was lost, so it is not known yet whether the key was saved. Do not paste it again. Studio looks for it. Until it is found, no other key can be saved and Resume is off.',
  sign_in_used: 'This sign-in was already used for another change. Sign in again.',
  sign_in_wrong_account: 'That was another Microsoft account. Sign in with your own.',
  sign_in_unreadable: 'The sign-in could not be read. Sign in again.',
  sign_in_start_expired: 'The check is more than ten minutes old. Paste the key again.',
  sign_in_time_missing: 'Microsoft did not say when you signed in, so nothing was saved.',
  sign_in_time_unreadable: 'The time of your sign-in could not be read, so nothing was saved.',
  sign_in_not_new: 'A new sign-in is needed after the check. Sign in again.',
  sign_in_too_old: 'Your sign-in is more than five minutes old. Sign in again.',
  second_factor_not_reported: 'Microsoft did not say whether you used your second factor, so nothing was saved.',
  second_factor_unreadable: 'Your second factor could not be confirmed, so nothing was saved.',
  second_factor_missing: 'This change needs your second factor. Sign in again and confirm with it.',
  passkey_missing: 'This change needs your passkey or security key. Sign in again and choose it instead of the password.',
  not_idle: 'Stop the ledger first, and wait until no video is being built.',
  confirm_mismatch: 'The details changed since they were shown. Nothing was saved. Paste the key again.',
  invalid_request: 'The details were not accepted. Nothing was saved.',
}
const SAME_CHECK = new Set(['sign_in_used', 'sign_in_wrong_account', 'sign_in_unreadable', 'sign_in_not_new', 'sign_in_too_old', 'second_factor_missing', 'passkey_missing'])
/** After these the same checked key can be tried again with one more sign-in; after anything else it is pasted again. */
export const mayTryAgain = code => SAME_CHECK.has(code)

const FORM = /^[!-9;-~]{1,100}:[!-9;-~]{1,100}$/
/** What is wrong with the pasted text, or ''. Decided here, before anything is sent. */
export function formProblem(text) {
  if (!text) return 'Paste the key first.'
  if (/^https?:/i.test(text) || text.includes('://')) return 'This is a web address, not a key. In Fal, copy the key itself.'
  if (/\s/.test(text)) return 'The key has a space or a line break in it. Copy it again in Fal.'
  return FORM.test(text) ? '' : 'This is not a whole Fal key. It has two parts with a colon between them.'
}

const hex = bytes => [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2, '0')).join('')
/** Only the SHA-256 of the key's ID, the part before the colon. */
export const fingerprint = async key => hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(key.slice(0, key.indexOf(':')))))

const bytesOf = text => Uint8Array.from(atob(text), c => c.charCodeAt(0))
/** One packet that only the key service can open, and only for this permit. */
export async function seal(key, publicKey, permit) {
  const encode = text => new TextEncoder().encode(text)
  const open = await crypto.subtle.importKey('spki', bytesOf(publicKey), { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
  const packet = await crypto.subtle.encrypt({ name: 'RSA-OAEP', label: encode(permit) }, open, encode(key))
  return btoa(String.fromCharCode(...new Uint8Array(packet)))
}

const HEX32 = /^[0-9a-f]{32}$/, HEX64 = /^[0-9a-f]{64}$/
const time = v => typeof v === 'string' && Number.isFinite(Date.parse(v))
const need = ok => { if (!ok) throw new Error('The Fal keys could not be read.') }
const STATES = ['in_use', 'not_confirmed', 'activated', 'can_return', 'recorded', 'ended', 'wrong_key', 'proving', 'waiting_for_activation', 'waiting_for_first_run']

export function readKeys(data) {
  need(data && typeof data.started === 'boolean' && Array.isArray(data.keys) && data.keys.length === (data.started ? 4 : 0))
  for (const [i, k] of data.keys.entries()) {
    need(k.purpose === PURPOSES[i] && HEX32.test(k.version) && time(k.expiresAt) && time(k.usableUntil) && Number.isInteger(k.daysLeft) && STATES.includes(k.state)
      && Array.isArray(k.heldBy) && k.heldBy.every(h => typeof h.job === 'string' && typeof h.execution === 'string' && time(h.since))
      && typeof k.warn === 'boolean' && typeof k.oldStillOn === 'boolean' && (k.candidateVersion === null || HEX32.test(k.candidateVersion))
      && (k.seenAt === null || time(k.seenAt)) && (k.savedBy === null || typeof k.savedBy === 'string')
      && typeof k.checksItself === 'boolean' && (k.refusedWhy === null || typeof k.refusedWhy === 'string'))
  }
  need(data.handedOver === null || typeof data.handedOver === 'boolean')
  const u = data.unclear
  need(u === null || (PURPOSES.includes(u.purpose) && time(u.since) && Number.isInteger(u.looks) && typeof u.mayEnd === 'boolean'))
  return data
}
export function readCheck(data) {
  need(data && PURPOSES.includes(data.purpose) && ['open', 'unanswered', 'superseded', 'passed', 'refused', 'used'].includes(data.state)
    && (data.state !== 'passed' || (time(data.expiresAt) && Array.isArray(data.permissions))))
  return data
}

/** The requests of the page. ``request`` is Studio's own signed-in request. */
export function createFalKeys({ request, project }) {
  const base = '/projects/' + project + '/fal-keys'
  const post = (path, body, signal, more = {}) => request(base + path, { method: 'POST', body, signal, interactive: false, ...more })
  const id = value => { need(HEX32.test(value)); return value }
  const confirmOf = data => { need(HEX64.test(data.confirm)); return data.confirm }
  return {
    status: async signal => readKeys(await request(base, { signal, interactive: false })),
    check: async (purpose, print, signal, endsOn) => id((await post('/checks', { purpose, ...(print ? { fingerprint: print } : {}), ...(endsOn ? { endsOn } : {}) }, signal)).checkId),
    result: async (check, signal) => readCheck(await request(base + '/checks/' + id(check), { signal, interactive: false })),
    preview: async (check, signal) => {
      const data = await post('/checks/' + id(check) + '/preview', {}, signal)
      need(HEX64.test(data.confirm) && time(data.expiresAt))
      return data
    },
    permit: async (check, confirm, ownerToken, signal) => {
      const data = await post('/checks/' + id(check) + '/permit', { confirm }, signal, { ownerToken })
      need(HEX64.test(data.permit) && typeof data.key === 'string')
      return data
    },
    save: async (permit, packet, signal) => {
      const data = await post('/save', { permit, packet }, signal)
      need(['saved', 'unclear'].includes(data.state))
      return data.state
    },
    startPreview: async signal => {
      const data = await post('/start/preview', {}, signal)
      need(HEX64.test(data.confirm) && Array.isArray(data.keys) && data.keys.length === 4 && data.keys.every((k, i) => k.purpose === PURPOSES[i] && time(k.expiresAt)))
      return data
    },
    start: (confirm, ownerToken, signal) => post('/start', { confirm }, signal, { ownerToken }),
    discardPreview: async (purpose, version, signal) => confirmOf(await post('/discard/preview', { purpose, version }, signal)),
    discard: (purpose, version, confirm, ownerToken, signal) => post('/discard', { purpose, version, confirm }, signal, { ownerToken }),
    runPreview: async (record, signal) => {
      const data = await post('/runs/preview', { record }, signal)
      need(HEX64.test(data.confirm) && data.execution === record.name && time(data.endedAt))
      return data
    },
    endRun: (record, confirm, ownerToken, signal) => post('/runs/close', { record, confirm }, signal, { ownerToken }),
    handoverPreview: async (receipt, signal) => confirmOf(await post('/handover/preview', { receipt }, signal)),
    handover: (receipt, confirm, ownerToken, signal) => post('/handover', { receipt, confirm }, signal, { ownerToken }),
    unclearPreview: async signal => confirmOf(await post('/unclear/preview', {}, signal)),
    endUnclear: (confirm, ownerToken, signal) => post('/unclear/close', { confirm }, signal, { ownerToken }),
  }
}

const RECORD = ['id', 'name', 'status', 'startTime', 'endTime']
/** The command that asks Azure about exactly one run. It only reads. */
export function askAzure(held) {
  const part = held.job.split('/')
  return `az containerapp job execution show --name ${part.at(-1)} --resource-group ${part[4]} --job-execution-name ${held.execution} --query "{id:id,name:name,status:properties.status,startTime:properties.startTime,endTime:properties.endTime}" --output json`
}
/** Azure's answer as ADMIN pasted it, or null. Only the five facts are taken. */
export function azureRecord(text) {
  try {
    const got = JSON.parse(text)
    return RECORD.every(k => typeof got[k] === 'string' && got[k]) ? Object.fromEntries(RECORD.map(k => [k, got[k]])) : null
  } catch { return null }
}

export const POLL_MS = 5000
const pause = (ms, signal) => new Promise((done, stop) => {
  const t = setTimeout(done, ms)
  signal?.addEventListener('abort', () => { clearTimeout(t); stop(new DOMException('Request aborted', 'AbortError')) }, { once: true })
})

/** Waits for Fal's answer about a key. Reads only. */
export async function waitForCheck(api, check, { signal, sleep = pause }) {
  for (;;) {
    let got = null
    try { got = await api.result(check, signal) } catch (cause) {
      if (signal?.aborted || ![0, 502, 503, 504].includes(cause?.status)) throw cause
    }
    if (got && got.state !== 'open') return got
    await sleep(POLL_MS, signal)
  }
}

/** One checked key, held in memory only, from "Check" to "Save". ``forget`` wipes it, and every way out calls it. */
export function createPaste({ api, signIn }) {
  let key = null, print = null, check = null, confirm = null
  const forget = () => { key = print = check = confirm = null }
  return {
    forget,
    held: () => key !== null,
    async check(purpose, text, { signal, sleep, endsOn } = {}) {
      forget()
      const wrong = formProblem(text)
      if (wrong) return { ok: false, text: wrong }
      key = text
      try {
        print = await fingerprint(text)
        check = await api.check(purpose, print, signal, endsOn)
        const got = await waitForCheck(api, check, { signal, sleep })
        if (got.state !== 'passed') {
          forget()
          return { ok: false, text: got.state === 'refused' ? WORDS[got.reason] ?? 'Fal’s answer does not allow this key. Nothing was saved.'
            : 'Fal’s list of keys was not read in time. Nothing was saved. Try again.' }
        }
        confirm = (await api.preview(check, signal)).confirm       // read now, so that the click can open the sign-in at once
        return { ok: true, result: got }
      } catch (cause) { forget(); throw cause }
    },
    /** Straight from the click: the sign-in window opens first. Resolves 'saved' or 'unclear'; the key is gone either way. */
    async save({ signal } = {}) {
      if (!key || !check || !confirm) throw new Error('Paste the key again.')
      const token = await signIn()
      let sent = false
      try {
        const one = await api.permit(check, confirm, token, signal)
        const packet = await seal(key, one.key, one.permit)
        sent = true
        return await api.save(one.permit, packet, signal)
      } catch (cause) {
        if (sent && !cause?.code) { forget(); return 'unclear' }   // no clear answer after sending: never sent again
        if (!mayTryAgain(cause?.code)) forget()
        throw cause
      } finally { if (sent) forget() }
    },
  }
}

/** Turns on a saved render key with Studio's existing steps. It never resumes the ledger. */
export async function activate(setup, { signal, onProgress = () => {}, runCheck, checkDone, previewChecked, confirmChecked }) {
  const before = await setup.status(signal)
  const open = before.check && before.check.purpose === 'replace' && Date.parse(before.check.expiresAt) > Date.now() ? before.check.challengeId : null
  const id = open ? await checkDone(setup, open, { signal, onProgress }) : await runCheck(setup, { signal, purpose: 'replace', onProgress })
  const old = before.activation?.activationId?.replace(/^activation:/, '')
  const args = { challenge_id: id, ...(old ? { replaces: 'activation:' + old } : {}) }
  const shown = await previewChecked(setup, 'record-activation', args, { signal })
  const done = await confirmChecked(setup, 'record-activation', args, shown, { signal, onProgress })
  if (done.state !== 'committed') throw new Error('The key was sent for activation, but that is not confirmed yet. Wait a minute, then look again.')
}

/** The state of one key in plain words. */
export function stateWords(k) {
  if (k.state === 'waiting_for_activation') return 'New key saved, not in use yet'
  if (k.state === 'waiting_for_first_run') return k.failedRuns ? 'New key saved. Its first run did not work; one more try follows' : 'New key saved. Waiting for its first good run'
  if (k.state === 'wrong_key') return 'STOP: the vault holds another key than the recorded one. The job does not use it'
  if (k.state === 'activated') return 'Turned on. No job has used it yet'
  if (k.state === 'not_confirmed') return 'Fal’s own list does not confirm this key. Check it in Fal'
  if (k.state === 'can_return') return 'Off since the last key change. That change came to nothing, so you can turn this key on again'
  if (k.checksItself && !['waiting_for_first_run', 'wrong_key'].includes(k.state)) return 'Ended, or refused by Fal. Replace it now'
  if (k.state === 'ended') return 'Ended. It cannot be used any more'
  if (k.state === 'recorded') return 'Written down. Not confirmed yet, or not seen at work in the last 24 hours'
  if (k.state === 'proving') return 'In use. The old version goes after the first finished paid shot'
  return 'In use'
}
