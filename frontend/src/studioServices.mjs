/** Release 5.4.2: "Stop the services" and "Start the services". What the owner reads next to the two buttons.
 *  Two parts are asked and shown on their own, because they stop on their own: video renders (the ledger) and the
 *  extras (voice-overs, translations, logos). An answer that is missing is said as unknown, never as stopped. */
import { dayTime, reasonText } from './filmVersions.mjs'

const dollars = micro => '$' + (micro / 1e6).toFixed(2)
const count = (n, one, many) => n + ' ' + (n === 1 ? one : many)
const UNFINISHED = ['prepared', 'unconfirmed', 'rendering', 'finishing']
const KIND = { film: 'A logo', voice: 'A voice-over', stills: 'A test picture', words: 'A translation or suggestion' }

export function readServices(d, money) {
  const whole = v => Number.isInteger(v) && v >= 0, time = v => typeof v === 'string' && Number.isFinite(Date.parse(v))
  if (d?.installed === false && Object.keys(d).length === 1) return 'off'      // said by the server itself, never concluded from an error
  if (!d || 'installed' in d || typeof d.stopped !== 'boolean' || typeof d.emptied !== 'boolean' || !(d.stopped_at === null || time(d.stopped_at)) || ![d.running, d.waiting, d.runs_today].every(whole) ||
      !(d.messages === null || whole(d.messages)) || !(d.running_until === null || time(d.running_until)) || !Array.isArray(d.failed) ||
      !d.failed.every(f => Object.hasOwn(KIND, f?.kind) && (f.reason === null || /^[a-z_]{2,40}$/.test(f.reason)) && time(f.ended_at)) || !(d.money === null || whole(d.money?.spent_micro))) throw new Error('The services gave an unexpected answer.')
  return { stopped: d.stopped, emptied: d.emptied, stoppedAt: d.stopped_at, running: d.running, waiting: d.waiting, runningUntil: d.running_until, runsToday: d.runs_today, messages: d.messages,
    failed: d.failed.map(f => ({ kind: f.kind, reason: f.reason, at: f.ended_at })), spentMicro: d.money?.spent_micro ?? null, money: d.money && money(d.money) }
}

/** 'on', 'stopped', 'off' (not installed) or 'unknown' for each part. */
export function parts({ ledger, extras }) {
  const a = ledger?.account
  return {
    renders: !a ? 'unknown' : a.admissionStopped && a.dispatchStopped ? 'stopped' : a.admissionStopped || a.dispatchStopped ? 'partly' : 'on',
    extras: extras === 'off' ? 'off' : !extras ? 'unknown' : extras.stopped ? extras.emptied ? 'stopped' : 'partly' : 'on',
  }
}

/** The report, as lines of plain words: [{ part, state, lines }]. */
export function report({ ledger, extras, builds }) {
  const now = parts({ ledger, extras }), open = builds ? builds.filter(b => UNFINISHED.includes(b.phase)).length : null
  const renders = [
    { on: 'On. New videos can be approved.', stopped: 'Stopped. No shot is sent to Fal.', partly: 'Only partly stopped. Press Stop the services again.', unknown: 'Could not be read. It may still be running.' }[now.renders],
    ...(open === null ? [] : [open ? `${count(open, 'video is', 'videos are')} not finished yet.` : 'No video is being made.']),
    ...(now.renders === 'stopped' && open ? ['A shot that Fal already has is still made and charged. The rest waits.'] : []),
    ...(ledger && !ledger.activation ? ['No render key is active.'] : []),
  ]
  const rows = [{ part: 'Video renders', state: now.renders, lines: renders }]
  if (now.extras === 'off') rows.push({ part: 'Voice-overs, translations and logos', state: 'off', lines: ['Not available yet.'] })
  else if (now.extras === 'unknown') rows.push({ part: 'Voice-overs, translations and logos', state: 'unknown', lines: ['Could not be read. They may still be running.'] })
  else rows.push({ part: 'Voice-overs, translations and logos', state: now.extras, lines: [
    extras.stopped ? `Stopped ${dayTime(extras.stoppedAt)}. Nothing new is approved or started.` : 'On.',
    extras.running ? `${count(extras.running, 'job is', 'jobs are')} working now${extras.stopped ? ' and will end before the next paid step' : ''}, until ${dayTime(extras.runningUntil)} at the latest.` : 'No job is working now.',
    extras.waiting ? `${count(extras.waiting, 'approved item waits', 'approved items wait')}${extras.stopped ? '. Start the services to go on.' : ' for the next start, within about 5 minutes.'}` : 'Nothing is waiting.',
    ...(extras.stopped && !extras.emptied ? ['Azure’s work list could not be emptied, so Azure may still start the job. Press Stop the services again.'] : []),
    ...(extras.messages === null ? ['Azure’s work list could not be read.'] : extras.stopped && extras.messages ? ['Azure may still start the job. It then ends without doing anything.'] : []),
    extras.money ? `Today: ${count(extras.runsToday, 'job run', 'job runs')}, ${dollars(extras.spentMicro)} counted, ${dollars(extras.money.leftMicro)} left.`
      : `Today: ${count(extras.runsToday, 'job run', 'job runs')}. A setting on the server is not valid, so nothing new can be approved.`,
    ...extras.failed.map(f => `${KIND[f.kind]} failed ${dayTime(f.at)}: ${reasonText(f.reason)}`),
  ] })
  return rows
}

async function part(work) {
  try { return { ok: true, value: await work() } } catch (cause) { return { ok: false, cause } }
}

/** Reads both parts. One that cannot be read never hides the other. */
export async function look({ readLedger, films }, signal) {
  const [ledger, extras] = await Promise.all([part(() => readLedger(signal)), films ? part(() => films.services(signal)) : { ok: true, value: 'off' }])
  return { ledger: ledger.ok ? ledger.value : null, extras: extras.ok ? extras.value : null }
}

/** Stops both parts at once, then says what is known. Neither waits for the other, and a failure is named. */
export async function stopAll({ stopLedger, films }, signal) {
  const [renders, extras] = await Promise.all([part(() => stopLedger(signal)), films ? part(() => films.stopServices(signal)) : { ok: true, value: 'off' }])
  const known = extras.ok && (extras.value === 'off' || (extras.value.stopped && extras.value.emptied && extras.value.messages === 0))
  const failed = [...(renders.ok && renders.value === 'stopped' ? [] : ['Video renders']), ...(known ? [] : ['Voice-overs, translations and logos'])]
  if (failed.length) return `Not confirmed as fully stopped: ${failed.join('; ')}. Press Stop the services again.`
  return extras.value.running ? 'The services are stopped. The job that is working now ends before its next paid step.' : 'The services are stopped.'
}
