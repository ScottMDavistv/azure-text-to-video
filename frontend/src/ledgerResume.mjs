// Release 5.3: the administrator's Resume without carrying a check ID anywhere. The server finds the open
// check; the lane and collector jobs attest it by themselves; this only starts it, waits, and reports.
// Every write is still previewed, confirmed by the administrator's own click and signed in for.
export const POLL_MS = 10000
export const RESUME_TRIES = 12
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
const incomplete = cause => cause?.code === 'evidence_incomplete'

/** 5.4: the one thing the ledger needs next, from its own status. */
export function nextStep(status, now = Date.now()) {
  const a = status?.account
  if (!a) return 'none'
  const key = status.activation
  const live = key?.state === 'active' && Date.parse(key.expiresAt) > now + 3600000
  if (live && status.policy && !status.policy.acceptedAt) return 'accept'
  if (live) return a.admissionStopped || a.dispatchStopped ? 'resume' : 'open'
  if (!a.baselineSet) return 'baseline'
  if (!a.admissionStopped || !a.dispatchStopped) return 'stop'
  if (key?.state === 'active') return 'end-key'
  return status.policy?.acceptedAt ? 'new-key' : status.policy ? 'accept' : 'none'
}

/** Words for the open check, or null. */
export function checkProgress(check, now = Date.now()) {
  if (!check || Date.parse(check.expiresAt) <= now) return null
  if (check.renderAttested && check.policyAttested) return 'Both key checks are done.'
  return check.renderAttested ? 'The render key is checked. Checking its limits with Fal…'
    : 'Waiting for the render job to check the key. This can take up to five minutes.'
}

/** Open a re-verify check and wait until both jobs have attested it. Resolves the check's ID for the next
 *  call only; it is never shown. */
export async function runCheck(api, { signal, purpose = 'reverify', onProgress = () => {}, sleep = pause, now = () => Date.now() }) {
  const args = { purpose }
  const opened = await api.run('activation-challenge', args, await api.preview('activation-challenge', args, signal), signal)
  const id = opened.result?.challengeId
  if (opened.state !== 'committed' || !id) throw new Error('The check was sent but is not confirmed yet. Refresh the status first.')
  return checkDone(api, id, { signal, onProgress, sleep, now })
}

/** Wait until both jobs have attested this open check. Reads only: nothing is opened, activated or resumed. */
export async function checkDone(api, id, { signal, onProgress = () => {}, sleep = pause, now = () => Date.now() }) {
  for (;;) {
    let check
    try { check = (await api.status(signal)).check } catch (cause) {
      if (signal?.aborted || ![0, 502, 503, 504].includes(cause?.status)) throw cause
      await sleep(POLL_MS)                         // a read only: the service may be starting
      continue
    }
    if (!check || check.challengeId !== id || Date.parse(check.expiresAt) <= now()) {
      throw new Error('The check ended before both jobs finished it, or the ledger was stopped again. Start the check again.')
    }
    onProgress(checkProgress(check, now()))
    if (check.renderAttested && check.policyAttested) return id
    await sleep(POLL_MS)
    if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError')
  }
}

/** What the administrator will confirm. Asked again while a collector run is still finishing. */
export const previewResume = (api, id, options) => previewChecked(api, 'resume', { challenge_id: id }, options)
export async function previewChecked(api, step, args, { signal, sleep = pause }) {
  for (let i = 1; ; i += 1) {
    try { return await api.preview(step, args, signal) } catch (cause) {
      if (signal?.aborted || !incomplete(cause) || i >= RESUME_TRIES) throw cause
      await sleep(POLL_MS)
    }
  }
}

/** Send exactly the confirmed step. Repeated only on "evidence incomplete", a definite refusal that means a
 *  collector run was under way; any other answer ends it. The confirmation is never replaced. */
export const confirmResume = (api, id, preview, options) => confirmChecked(api, 'resume', { challenge_id: id }, preview, options)
export async function confirmChecked(api, step, args, preview, { signal, onProgress = () => {}, sleep = pause }) {
  for (let i = 1; ; i += 1) {
    try { return await api.run(step, args, preview, signal) } catch (cause) {
      if (signal?.aborted || !incomplete(cause) || i >= RESUME_TRIES) throw cause
      onProgress('A balance reading is under way. Trying the same step again by itself…')
      await sleep(POLL_MS)
    }
  }
}
