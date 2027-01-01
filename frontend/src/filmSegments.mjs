// Release 5.5 (R220): the private list of saved clips. Every answer is checked before it is shown; an odd one is an error.
import { versionProblem } from './filmVersions.mjs'

const ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/, SHA = /^[0-9a-f]{64}$/
const whole = (v, high = 1e14) => Number.isInteger(v) && v >= 0 && v <= high
const time = v => typeof v === 'string' && Number.isFinite(Date.parse(v))
const refuse = () => { throw new Error('The list of clips could not be read.') }
const STATES = ['saved', 'binned', 'gone', 'missing', 'not_saved']

export function readSegmentList(d, projectId) {
  if (!d || d.project_id !== projectId || !whole(d.bytes) || !whole(d.left_out) || ![undefined, true].includes(d.no_files) || ![undefined, true].includes(d.ledger_cut) || !Array.isArray(d.videos) ||
      !d.videos.every(v => ID.test(v?.quote_id ?? '') && (v.approved_at === null || time(v.approved_at)) && (v.newest_at === null || time(v.newest_at)) && whole(v.clips, 99) && whole(v.binned, 99) && whole(v.bytes))) refuse()
  return { bytes: d.bytes, leftOut: d.left_out, noFiles: d.no_files === true, ledgerCut: d.ledger_cut === true, videos: d.videos.map(v => ({ id: v.quote_id, at: v.approved_at ?? v.newest_at, clips: v.clips, binned: v.binned, bytes: v.bytes })) }
}
export function readClip(c) {
  if (!c || !whole(c.position, 99) || !c.position || !whole(c.duration_s, 3600) || !STATES.includes(c.state) || !(c.until === null || time(c.until)) ||
      (c.state !== 'not_saved' && c.until !== null) || (c.state !== 'not_saved' && !(whole(c.size_bytes) && SHA.test(c.sha256 ?? '') && time(c.saved_at)))) refuse()
  return { position: c.position, seconds: c.duration_s, state: c.state, bytes: c.size_bytes, savedAt: c.saved_at, until: c.until }
}
export function readVideoSegments(d, quoteId) {
  if (!d || d.quote_id !== quoteId || !Array.isArray(d.clips)) refuse()
  return d.clips.map(readClip)
}
export function readUses(d, quoteId, position) {
  if (!d || d.quote_id !== quoteId || d.position !== position || typeof d.in_use !== 'boolean' || !SHA.test(d.confirm ?? '') || !Array.isArray(d.used_by) ||
      !d.used_by.every(u => ID.test(u?.quote_id ?? '') && (u.finished_at === null || time(u.finished_at)))) refuse()
  return { inUse: d.in_use, confirm: d.confirm, usedBy: d.used_by.map(u => ({ id: u.quote_id, at: u.finished_at })) }
}
export function readChanged(d, quoteId, position) {
  const clip = d?.quote_id === quoteId ? readClip(d.clip) : refuse()
  return clip.position === position ? clip : refuse()
}

/** Kilobytes and megabytes as people read them. */
export const size = bytes => bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : bytes >= 1e6 ? `${Math.round(bytes / 1e6)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} KB`

/** Whole days that are left, never more than there are. */
export function daysLeft(until, now = Date.now()) {
  return Math.max(0, Math.floor((Date.parse(until) - now) / 86400000))
}
const days = n => n === 0 ? 'less than a day' : n === 1 ? '1 day' : `${n} days`

export function clipState(clip, now = Date.now()) {
  if (clip.state === 'binned') return 'In the bin. You can take it back at any time.'
  if (clip.state === 'gone') return 'Deleted. Its cost stays on record.'
  if (clip.state === 'missing') return 'The file was not found. You did not delete it; this needs a look.'
  if (clip.state === 'not_saved') return clip.until ? `Not saved: our check did not accept the file. Fal keeps its own copy for ${days(daysLeft(clip.until, now))} at most; we did not ask whether it is still there.` : 'Not saved: our check did not accept the file. Fal had a copy; we did not ask whether it is still there.'
  return 'Saved'
}

const TEXT = {
  segment_missing: 'This clip is not there.', segment_gone: 'This clip was deleted for good.', segment_in_use: 'A video that is being made needs this clip. Try again when it is finished.',
  segment_in_bin: 'This clip is in the bin. Take it back first.', segment_not_in_bin: 'This clip is not in the bin.', segment_not_checked: 'A single clip has no content check of its own, so it cannot be downloaded. The finished video can.', segment_unproven: 'This clip does not match its record. Nothing was changed.',
  confirm_mismatch: 'Something changed since you looked. Read it again, then decide.' }
export const segmentProblem = cause => Object.hasOwn(TEXT, cause?.code ?? '') ? TEXT[cause.code] : versionProblem(cause)

/** The calls, over Studio's own signed-in request. */
export function segmentsApi(request, projectId, video) {
  const root = '/projects/' + projectId + '/film-segments'
  const id = v => ID.test(v) ? v : refuse()
  const clip = (q, n) => root + '/' + id(q) + '/' + (whole(n, 99) && n ? n : refuse())
  const quiet = (path, signal, more = {}) => request(path, { signal, interactive: false, ...more })
  return {
    list: async signal => readSegmentList(await quiet(root, signal), projectId),
    video: async (q, signal) => readVideoSegments(await quiet(root + '/' + id(q), signal), q),
    uses: async (q, n, signal) => readUses(await quiet(clip(q, n) + '/uses', signal), q, n),
    toBin: async (q, n, confirm, signal) => readChanged(await quiet(clip(q, n) + '/bin', signal, { method: 'POST', body: { confirm } }), q, n),
    back: async (q, n, signal) => readChanged(await quiet(clip(q, n) + '/back', signal, { method: 'POST' }), q, n),
    file: (q, n, signal) => quiet(clip(q, n) + '/file', signal, video),
  }
}
