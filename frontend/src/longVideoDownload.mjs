// Release 5.2.2: the lifecycle of the owner's long-video download in Studio.
//
// ChatGPT review of ed6f317, Medium 5: switching quotes (typed, or with the
// approved-quote shortcut) while a download runs must never show the previous
// quote's error or video under the new one, and must revoke the previous
// video's private object URL. Every change of quote goes through select(); a
// result is published only for the still-current task of the still-selected
// quote; every URL ever made is revoked when replaced, cleared or closed.

const QUOTE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

/**
 * @param {{
 *   download: (quoteId: string, signal: AbortSignal) => Promise<Blob>,
 *   describe: (cause: unknown) => string,
 *   publish: (view: { selected: string, busy: boolean, notice: { quote: string, text: string } | null,
 *                     video: { quote: string, url: string } | null }) => void,
 *   makeUrl?: (blob: Blob) => string,
 *   revokeUrl?: (url: string) => void,
 * }} options
 */
export function createDownloadSlot({ download, describe, publish, makeUrl, revokeUrl }) {
  const make = makeUrl ?? (blob => URL.createObjectURL(blob))
  const revoke = revokeUrl ?? (url => URL.revokeObjectURL(url))
  let selected = ''
  let task = null
  let notice = null
  let video = null
  let closed = false

  const emit = () => { if (!closed) publish({ selected, busy: task !== null, notice, video }) }
  const dropVideo = () => {
    if (video) revoke(video.url)
    video = null
  }
  const stop = () => {
    task?.abort()
    task = null
  }

  const reset = (value) => {
    stop()
    selected = String(value).trim().toLowerCase()
    notice = null
    dropVideo()
    emit()
  }

  return {
    /** The only way to change the quote: abort, clear the notice, revoke the video.
     *  Re-selecting the same quote keeps its download or finished video (pre-review Low 4). */
    select(value) {
      if (closed || String(value).trim().toLowerCase() === selected) return
      reset(value)
    },
    /** Start over on value (a new slot taking over a kept selection; pre-review Low 5). */
    reset(value) {
      if (!closed) reset(value)
    },
    async start() {
      const quoteId = selected
      if (closed || task || !QUOTE_ID.test(quoteId)) return
      const mine = new AbortController()
      task = mine
      notice = null
      dropVideo()
      emit()
      const current = () => !closed && task === mine && !mine.signal.aborted && selected === quoteId
      try {
        const blob = await download(quoteId, mine.signal)
        if (current()) video = { quote: quoteId, url: make(blob) }
      } catch (cause) {
        if (current()) notice = { quote: quoteId, text: describe(cause) }
      } finally {
        if (task === mine) {
          task = null
          emit()
        }
      }
    },
    /** On close: abort, revoke, and publish nothing further. */
    close() {
      stop()
      dropVideo()
      closed = true
    },
  }
}
