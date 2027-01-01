import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { FAL_QUOTE_MODELS, makePreviewPlan, MAX_DRAFT_SHOTS, moveDraftShot, pasteShotLines, shotSeconds, SOUNDS, type Sound,
  type BoundQuote, type DraftPlan, type DraftPreview, type DraftShot, type FalQuoteModel,
  stopNotice, approveRefusal, type FilmPlace, type RedoRequest, type LedgerPreview, type QuoteCancellation } from './longVideoDraft.mjs'
import { OwnerSignInError, VideoApiError } from './secureJourney.mjs'
import { createBuildWatch, forgetBuild, keyEndsText, readinessText, readWhenReady, rememberBuild, rememberedBuild, shortText, undecided,
  type Build, type BuildList, type BuildView, type BuildWatch } from './longVideoBuild.mjs'
import { LongVideoBuilds } from './LongVideoBuilds'
import { LongVideoRedo } from './LongVideoRedo'
import { LongVideoShotImages, type AddImage, type PickedImage } from './LongVideoShotImages'
import { safetyText } from './contentSafety.mjs'
import { StudioReleaseItems } from './StudioRelease'
import { LongVideoMoney } from './LongVideoMoney'
import { createDownloadSlot, type DownloadSlot, type DownloadView } from './longVideoDownload.mjs'
import { StudioSpending } from './StudioSpending'
import type { StudioBilling } from './studioSpending.mjs'
import type { OldPrompt } from './filmVersions.mjs'
import { StudioPages, type StudioExtras } from './StudioPages'
import './LongVideoStudio.css'

type EditableShot = Omit<DraftShot, 'images'> & { id: number; images?: readonly PickedImage[] }
// Event-time clock for the stop controls (never called while rendering).
const eventTime = () => performance.now()
const QUOTE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)

function previewProblem(cause: unknown) {
  if (cause instanceof VideoApiError) {
    switch (cause.status) {
      case 401: return 'Connect your Microsoft session in Studio to read this estimate.'
      case 403: return 'An estimate is available only to the project owner.'
      case 404:
      case 405:
      case 503: return 'Long-video estimates are unavailable on this Studio connection.'
      case 413:
      case 422: return 'This plan did not meet the server’s limits. Review the prompts, shot count and total duration.'
    }
  }
  return 'Could not verify an estimate. No render was submitted.'
}

// 12-21: the ledger's own reason, in plain words. Unknown codes fall back to the general message.
const LEDGER_REASONS: Record<string, string> = {
  redo_base_unavailable: 'This video’s saved shots could not be confirmed, so they cannot be reused. Nothing was approved or charged.',
  reference_image_changed: 'A reference image is no longer the one this quote was made with. Get a fresh quote. Nothing was approved.',
  reference_images_off: 'Reference images are not turned on yet. Remove them to continue. Nothing was approved.',
  reference_images_invalid: 'The reference images were not accepted. Remove them and add them again. Nothing was approved.',
  image_missing: 'A reference image could not be found. Remove it and add it again. Nothing was approved.',
  format_not_enabled: 'The administrator needs to accept the key risk in Ledger setup before this model or pictures can be used.',
  policy_not_accepted: 'The administrator needs to accept the key policy first. Nothing was approved.',
  activation_mismatch: 'The render key was approved for a different list of models. The administrator needs to renew it. Nothing was approved.',
  shot_duration_unsupported: 'One of these lengths is not offered for this video’s model. Nothing was approved.',
  sound_invalid: 'This video’s model does not offer that sound choice. Choose Silent or All sound. Nothing was approved.',
  redo_invalid: 'The chosen shots were not accepted. Nothing was approved.',
  account_missing: 'The capacity ledger has not been set up yet, so it cannot show the hold. Nothing was approved.',
  invalid_request: 'The ledger could not read this quote’s plan. Nothing was approved.',
  shot_prompt_exceeds_profile: 'A shot prompt is longer than the ledger allows for this model. Shorten it and request a fresh quote. Nothing was approved.',
  quote_binding_invalid: 'This quote no longer matches what was stored. Request a fresh quote. Nothing was approved.',
  invalid_quote_id: 'This quote ID was not accepted. Request a fresh quote. Nothing was approved.',
  quote_policy_or_snapshot_changed: 'The quote limits changed since this quote was made. Request a fresh quote. Nothing was approved.',
  price_unavailable: 'The ledger has no current Fal price yet, so it cannot show the hold. Prices arrive from the collector’s regular price check. Nothing was approved.',
  price_invalid: 'The ledger’s Fal price did not pass its checks, so it cannot show the hold. Nothing was approved.',
  shape_not_allowed: 'One of these shot lengths is not enabled in the ledger. Nothing was approved.',
  lane_disabled: 'Long-video rendering is not enabled in the ledger. Nothing was approved.',
  lane_fenced: 'The ledger is holding all new work until Fal’s records catch up. Nothing was approved; try again later.',
  lane_busy: 'The ledger is busy with another plan. Nothing was approved; try again later.',
  cutoff_passed: 'The approval window for this quote has passed. Request a fresh quote.',
  quote_expired: 'This quote has expired. Request a fresh quote.',
  confirm_mismatch: 'The price or plan changed after the maximum was shown. Nothing was approved.',
  build_not_prepared: 'This quote is no longer the one waiting to be built. Request a fresh quote. Nothing was approved.',
  build_unconfirmed: 'An earlier build is still being checked. Nothing was approved.',
  approval_exists: 'An approval record already exists for this quote (it may be approved or stopped). Check its status before doing anything else.',
  insufficient_capacity: 'The money at Fal, less what is held and the reserve, does not cover this plan’s maximum charge. If you add money at Fal, it counts by itself within a few minutes. Nothing was approved.',
  admission_stopped: 'The ledger is not accepting new approvals right now. Nothing was approved.',
  freeze_active: 'The ledger is frozen for a balance check. Nothing was approved; try again later.',
  owner_required: 'Owner sign-in for the ledger was not accepted. Nothing was approved.',
  owner_token_stale: 'Your owner sign-in has expired. Nothing was approved.',
  owner_token_used: 'That owner sign-in was already used. Nothing was approved.',
  not_ready: 'The ledger is waiting for a fresh balance and price reading. Nothing was approved; try again in a minute or two.',
  activation_missing: 'No render key is approved. Nothing was approved.',
  activation_expired: 'The render key’s approval has ended. The administrator needs to renew it. Nothing was approved.',
  activation_revoked: 'The render key’s approval was ended. Nothing was approved.',
}
// 5.3: data that arrives by itself. Reading the maximum is repeated for these; a build never is.
const ARRIVING = new Set(['price_unavailable', 'account_missing'])

function ledgerProblem(cause: unknown, fallback: string) {
  const code = cause instanceof VideoApiError ? cause.code : undefined
  return safetyText(cause) ?? ((code && LEDGER_REASONS[code]) || fallback)
}

function downloadProblem(cause: unknown) {
  if (cause instanceof VideoApiError) {
    switch (cause.status) {
      case 401: return 'Connect your Microsoft session in Studio to download this video.'
      case 403: return 'Only the project owner can download this video.'
      case 404: return 'This video is not published yet. Check again after every shot is settled and the video is assembled.'
      case 409: return 'The published video could not be verified, so nothing was downloaded.'
      case 502: return 'The download did not match the published video and was discarded.'
    }
  }
  return 'The download did not finish. Nothing was changed; you can try again.'
}

export default function LongVideoStudio({ projectName, estimate, onClose, quoteConnection, readBilling, stop, stopStatus, download, pages, oldPrompts }: {
  projectName: string
  estimate: (plan: DraftPlan, signal: AbortSignal) => Promise<DraftPreview>
  quoteConnection?: {
    mint: (plan: DraftPlan, signal: AbortSignal) => Promise<BoundQuote>
    approve: (quote: BoundQuote, signal: AbortSignal) => Promise<void>
    fixture: boolean
    // R184 (protocol v3): approval goes through the capacity ledger with owner sign-in.
    ledger?: {
      preview: (quote: BoundQuote, signal: AbortSignal) => Promise<LedgerPreview>
      approve: (quote: BoundQuote, preview: LedgerPreview, signal: AbortSignal) => Promise<'approved' | 'approval_pending_confirmation'>
      // Release 5.3: the server's own record of every build, so nothing depends on this page staying open.
      projectId: string
      addImage?: AddImage
      redo: (baseId: string, film: readonly FilmPlace[], body: RedoRequest, signal: AbortSignal) => Promise<BoundQuote>
      list: (signal: AbortSignal) => Promise<BuildList>
      status: (quoteId: string, signal: AbortSignal) => Promise<Build>
    }
  }
  // Release 5.2.1: the owner's stop, offered whatever the quote flags are.
  stop?: (quoteId: string, signal: AbortSignal) => Promise<QuoteCancellation>
  stopStatus?: (quoteId: string, signal: AbortSignal) => Promise<QuoteCancellation>
  // Release 5.2.2: the owner's private download of a published long video.
  download?: (quoteId: string, signal: AbortSignal) => Promise<Blob>
  // Release 5.4: Studio's pages around the same quotes and builds, and the stored prompts for a redo.
  pages?: StudioExtras
  oldPrompts?: (quoteId: string, signal: AbortSignal) => Promise<OldPrompt[]>
  onClose: () => void
  readBilling?: (signal: AbortSignal) => Promise<StudioBilling>
}) {
  const nextId = useRef(2)
  const [sharedBrief, setBrief] = useState('')
  const [shots, setShots] = useState<EditableShot[]>([{ id: 1, prompt: '', duration_s: 10 }])
  const [pasted, setPasted] = useState('')
  const [preview, setPreview] = useState<DraftPreview | null>(null)
  const [notice, setNotice] = useState('')
  const [refused, setRefused] = useState<{ text: string; cause: unknown } | null>(null)      // R259: what a shown refusal was about
  const named = (cause: unknown, fallback: string) => { const text = ledgerProblem(cause, fallback); setRefused({ text, cause }); return text }
  const [busy, setBusy] = useState(false)
  const [model, setModel] = useState<FalQuoteModel>('happywan-720p')
  const [sound, setSound] = useState<Sound>('scene')
  const [quote, setQuote] = useState<BoundQuote | null>(null)
  const [approval, setApproval] = useState<'idle' | 'busy' | 'reserved' | 'unknown'>('idle')
  const [redo, setRedo] = useState<{ id: string; film: FilmPlace[] } | null>(null)
  const [ledgerHold, setLedgerHold] = useState<{ quote: string; preview: LedgerPreview } | null>(null)
  const inFlight = useRef<AbortController | null>(null)
  // Release 5.2.1: the owner's live stop. Two steps, so a stray tap can't stop a plan.
  const [stopId, setStopId] = useState('')
  const [stopArmed, setStopArmed] = useState(false)
  const armedAt = useRef(0)
  const [stopBusy, setStopBusy] = useState(false)
  // Each notice names the quote it was verified for and shows only while that
  // quote is selected, so a stale or switched answer never reads as this quote's.
  const [stopNoticeFor, setStopNotice] = useState<{ quote: string; text: string } | null>(null)
  // A repeated stop is safe (the API records it once and never releases money
  // twice), so there is no lock; this only stops one gesture sending two writes.
  // One synchronous slot for both stop and status, so a read can never overlap
  // (and overwrite) a stop, and vice versa.
  const stopInFlight = useRef(false)
  const armedQuote = useRef('')
  // The last stop the server confirmed, per quote: a later failed or stale read
  // never replaces it (a recorded stop cannot be undone).
  const [verifiedStops, setVerifiedStops] = useState<Record<string, string>>({})
  const [billing, setBilling] = useState<StudioBilling>({})
  // Release 5.2.2: download of a published plan (read-only; no money moves).
  // ChatGPT ed6f317 Medium 5: one slot owns the download's task, notice and
  // private URL (longVideoDownload.mjs). Every quote change goes through
  // select(); results and notices name their quote; URLs are revoked when
  // replaced and on close.
  const [buildView, setBuildView] = useState<BuildView | null>(null)
  const buildWatch = useRef<BuildWatch | null>(null)
  const sent = useRef<string | null>(null)      // a build sent from here whose fate the server has not told yet
  const ledgerRef = useRef(quoteConnection?.ledger)
  const buildsProject = quoteConnection?.ledger?.projectId
  const [downloadId, setDownloadId] = useState('')
  const [downloadView, setDownloadView] = useState<DownloadView>({ selected: '', busy: false, notice: null, video: null })
  const downloadSlot = useRef<DownloadSlot | null>(null)
  const downloadRef = useRef(download)
  const downloadIdRef = useRef('')
  useEffect(() => { downloadRef.current = download; downloadIdRef.current = downloadId; ledgerRef.current = quoteConnection?.ledger })
  useEffect(() => {
    if (!buildsProject) return
    const storage = () => window.localStorage
    const gone = () => Promise.reject(new Error('Builds are unavailable'))
    const watch = createBuildWatch({
      list: signal => ledgerRef.current?.list(signal) ?? gone(),
      status: (id, signal) => ledgerRef.current?.status(id, signal) ?? gone(),
      visible: () => document.visibilityState !== 'hidden',
      publish: view => {
        setBuildView(view)
        const known = view.build
        if (!known || known.id !== sent.current || undecided(known.phase)) return
        sent.current = null                          // the server's record has decided
        forgetBuild(storage, buildsProject)
        if (known.phase === 'not_approved') {
          setApproval('idle')
          setPreview(null)
          setQuote(null)
          setLedgerHold(null)
          setNotice('That build was not approved. Nothing was held or charged. Get a fresh quote to build it.')
        } else {
          setApproval('reserved')
          setNotice('')
        }
      },
    })
    buildWatch.current = watch
    const onVisible = () => { if (document.visibilityState !== 'hidden') watch.refresh() }
    document.addEventListener('visibilitychange', onVisible)
    // the first read starts from a timer, not in the effect body (react-hooks/set-state-in-effect)
    const first = window.setTimeout(() => {
      const waiting = rememberedBuild(storage, buildsProject)
      if (waiting) {
        sent.current = waiting
        setApproval('unknown')
        watch.track(waiting)
      } else watch.refresh()
    }, 0)
    return () => {
      window.clearTimeout(first)
      document.removeEventListener('visibilitychange', onVisible)
      watch.close()
      if (buildWatch.current === watch) buildWatch.current = null
    }
  }, [buildsProject])
  useEffect(() => {
    const slot = createDownloadSlot({
      download: (quoteId, signal) => {
        const read = downloadRef.current
        return read ? read(quoteId, signal) : Promise.reject(new Error('Download is unavailable'))
      },
      describe: downloadProblem,
      publish: setDownloadView,
    })
    downloadSlot.current = slot
    // Pre-review Low 5: a slot created while a quote is already typed (an
    // effect re-run that kept state) takes over that selection with a cleared
    // view, so the button works and no revoked URL is shown.
    slot.reset(downloadIdRef.current)
    return () => {
      slot.close()
      if (downloadSlot.current === slot) downloadSlot.current = null
    }
  }, [])

  useEffect(() => {
    if (!readBilling) return
    const request = new AbortController()
    void readBilling(request.signal).then(result => {
      if (!request.signal.aborted) setBilling(result)
    }).catch(() => {
      if (!request.signal.aborted) setBilling({})
    })
    return () => request.abort()
  }, [readBilling])

  useEffect(() => () => inFlight.current?.abort(), [])
  useEffect(() => {
    if (!preview) return
    const timer = window.setTimeout(() => {
      setPreview(null)
      setQuote(null)
      setLedgerHold(null)
      setNotice(current => current || 'This quote or estimate expired. Request a fresh one.')
    }, Math.max(0, preview.expires - Date.now()))
    return () => window.clearTimeout(timer)
  }, [preview])

  function invalidate() {
    inFlight.current?.abort()
    inFlight.current = null
    setBusy(false)
    setPreview(null)
    setQuote(null)
    setLedgerHold(null)
    setNotice('')
  }

  function changeShots(next: EditableShot[]) {
    invalidate()
    setShots(next)
  }

  function newShot(shot: Omit<DraftShot, 'images'>): EditableShot {
    return { ...shot, id: nextId.current++ }
  }

  function importShots() {
    try {
      const isBlank = shots.length === 1 && !shots[0].prompt.trim()
      const existing = isBlank ? [] : shots
      const added = pasteShotLines(pasted, MAX_DRAFT_SHOTS - existing.length, quoteConnection ? model : undefined).map(newShot)
      changeShots([...existing, ...added])
      setPasted('')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'The pasted shots could not be added.')
    }
  }

  const happy = !!quoteConnection && model === 'happywan-720p'
  const lengths = shotSeconds(quoteConnection ? model : undefined)
  // Another model may not offer a shot's length: the nearest one it has is shown, never sent unseen.
  function changeModel(next: FalQuoteModel) {
    invalidate()
    setModel(next)
    const offered = shotSeconds(next)
    setShots(shots.map(row => offered.includes(row.duration_s) ? row
      : { ...row, duration_s: offered.reduce((a, b) => Math.abs(b - row.duration_s) < Math.abs(a - row.duration_s) ? b : a) }))
  }

  async function requestEstimate(event: FormEvent) {
    event.preventDefault()
    if (inFlight.current || approval !== 'idle') return
    let plan
    try {
      plan = makePreviewPlan(sharedBrief, shots.map(({ prompt, duration_s, images }) => ({ prompt, duration_s,
        ...(happy && images?.length ? { images: images.map(x => x.image) } : {}) })), quoteConnection ? model : undefined, happy ? sound : undefined)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'This draft could not be verified.')
      return
    }
    invalidate()
    const task = new AbortController()
    inFlight.current = task
    setBusy(true)
    try {
      if (quoteConnection) {
        const exact = await quoteConnection.mint(plan, task.signal)
        if (inFlight.current === task && !task.signal.aborted) {
          setPreview(exact)
          setQuote(exact)
          if (quoteConnection.ledger) await readHold(exact, task)
        }
      } else {
        const result = await estimate(plan, task.signal)
        if (inFlight.current === task && !task.signal.aborted) setPreview(result)
      }
    } catch (error) {
      if (inFlight.current === task && !task.signal.aborted) setNotice(named(error, previewProblem(error)))
    } finally {
      if (inFlight.current === task) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  // 5.3: a quote for only the shots being made again. The server takes every reused clip from its own records.
  async function requestRedo(body: RedoRequest) {
    const ledger = quoteConnection?.ledger
    if (!ledger || !redo || inFlight.current || approval !== 'idle') return
    invalidate()
    const task = new AbortController()
    inFlight.current = task
    setBusy(true)
    try {
      const exact = await ledger.redo(redo.id, redo.film, body, task.signal)
      if (inFlight.current === task && !task.signal.aborted) {
        setPreview(exact)
        setQuote(exact)
        await readHold(exact, task)
      }
    } catch (cause) {
      if (inFlight.current === task && !task.signal.aborted) setNotice(named(cause, previewProblem(cause)))
    } finally {
      if (inFlight.current === task) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  // Reads exactly what the ledger would hold: the maximum the owner approves with Build Video. Nothing is
  // approved or spent. 5.3: it follows the quote by itself, and waits for a starting service or a price.
  async function readHold(exact: BoundQuote, task: AbortController) {
    const ledger = quoteConnection?.ledger
    if (!ledger) return
    const current = () => !task.signal.aborted && inFlight.current === task
    try {
      const hold = await readWhenReady(() => ledger.preview(exact, task.signal), {
        signal: task.signal, until: exact.expires,
        waitFor: cause => cause instanceof VideoApiError && ARRIVING.has(cause.code ?? ''),
        onWait: () => { if (current()) setNotice('Getting the current maximum price. This can take a minute or two while the service starts.') },
      })
      if (current()) {
        setLedgerHold({ quote: exact.id, preview: hold })
        setNotice('')
        buildWatch.current?.refresh()                         // the summary now says whether this maximum fits
      }
    } catch (cause) {
      if (current()) setNotice(named(cause, 'The maximum price was not confirmed. Nothing was approved. Try reading it again, or get a fresh quote.'))
    }
  }

  async function reviewLedgerHold() {
    if (!quoteConnection?.ledger || !quote || (!quote.film && quote.model_id !== model) || quote.expires <= Date.now() ||
        approval !== 'idle' || inFlight.current) return
    const task = new AbortController()
    inFlight.current = task
    setBusy(true)
    setNotice('')
    try {
      await readHold(quote, task)
    } finally {
      if (inFlight.current === task) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  // Build Video: the one authorization (owner sign-in for Ledger.Owner). It approves exactly the maximum shown,
  // for exactly this quote, and is sent once. Everything after it runs on the server.
  async function buildVideo() {
    const ledger = quoteConnection?.ledger
    if (!ledger || !quote || !ledgerHold || ledgerHold.quote !== quote.id || quote.expires <= Date.now() ||
        approval !== 'idle' || inFlight.current) return
    const storage = () => window.localStorage
    const task = new AbortController()
    inFlight.current = task
    setApproval('busy')
    setNotice('')
    // from here the server's record decides, whatever happens to this page or the answer
    const follow = () => {
      sent.current = quote.id
      setApproval('unknown')
      setNotice('')
      buildWatch.current?.track(quote.id)
    }
    rememberBuild(storage, ledger.projectId, quote.id)
    try {
      await ledger.approve(quote, ledgerHold.preview, task.signal)
      if (!task.signal.aborted && inFlight.current === task) follow()
    } catch (cause) {
      if (!task.signal.aborted && inFlight.current === task) {
        if (cause instanceof OwnerSignInError) {              // nothing left this browser
          forgetBuild(storage, ledger.projectId)
          setApproval('idle')
          setNotice('Owner sign-in did not finish, so nothing was sent. Select Build Video to try again.')
          return
        }
        const code = cause instanceof VideoApiError ? cause.code : undefined
        const refusal = approveRefusal(cause instanceof VideoApiError ? cause.status : undefined, code,
          new Set(Object.keys(LEDGER_REASONS)))
        // ChatGPT P9d H1 and 5.3 H3: a refusal of THIS request, "unconfirmed" or elapsed time never prove
        // the quote has no approval. Only the ledger's permanent "not approved" record ends the tracking.
        let found: Build | null
        try { found = refusal.named ? await ledger.status(quote.id, task.signal) : null } catch { found = null }
        if (task.signal.aborted || inFlight.current !== task) return
        if (found?.phase !== 'not_approved') {
          follow()
          return
        }
        forgetBuild(storage, ledger.projectId)
        setApproval('idle')
        setLedgerHold(null)
        setPreview(null)                                      // that quote is closed for good
        setQuote(null)
        const detail = code === 'insufficient_capacity' && buildView?.account?.quote?.id === quote.id ? shortText(buildView.account) : ''
        const why = (named(cause, 'The build was not approved. Nothing was held or charged.') + ' ' + detail).trim()
        setNotice(why.includes('fresh quote') ? why : why + ' Get a fresh quote to try again.')
      }
    } finally {
      if (inFlight.current === task) inFlight.current = null
    }
  }

  async function approveCurrentQuote() {
    if (quoteConnection?.ledger) return
    if (!quoteConnection || !quote || quote.model_id !== model || quote.expires <= Date.now() ||
        approval !== 'idle' || inFlight.current) return
    const task = new AbortController()
    inFlight.current = task
    setApproval('busy')
    setNotice('')
    try {
      await quoteConnection.approve(quote, task.signal)
      if (!task.signal.aborted && inFlight.current === task) {
        setApproval('reserved')
        setNotice('Quote approved and budget reserved. No render was started from this screen.')
      }
    } catch {
      if (!task.signal.aborted && inFlight.current === task) {
        setApproval('unknown')
        setNotice('Approval was not confirmed. Check the existing quote before taking another action.')
      }
    } finally {
      if (inFlight.current === task) inFlight.current = null
    }
  }

  const selectedQuote = stopId.trim().toLowerCase()
  async function stopPlan() {
    const quoteId = selectedQuote
    if (!stop || stopBusy || stopInFlight.current || !QUOTE_ID.test(quoteId)) return
    if (!stopArmed || armedQuote.current !== quoteId) {
      armedAt.current = eventTime()
      armedQuote.current = quoteId
      setStopArmed(true)
      setStopNotice(null)
      return
    }
    // A fast double-tap must not arm and confirm in one gesture.
    if (eventTime() - armedAt.current < 600) return
    // Consume the confirmation and claim the slot synchronously, before any
    // re-render, so two confirm events can never send two requests.
    armedQuote.current = ''
    stopInFlight.current = true
    setStopArmed(false)
    setStopBusy(true)
    const task = new AbortController()
    try {
      const result = await stop(quoteId, task.signal)
      const text = stopNotice(result)
      setVerifiedStops(current => ({ ...current, [quoteId]: text }))
      setStopNotice({ quote: quoteId, text })
      buildWatch.current?.refresh()
    } catch (cause) {
      const forbidden = cause instanceof VideoApiError && cause.status === 403
      setStopNotice({ quote: quoteId, text: forbidden
        ? 'Only the project owner can stop this plan.'
        : 'The stop was not confirmed and may still take effect. Use “Check stop status”; pressing Stop rendering again is safe and never releases money twice.' })
    } finally {
      stopInFlight.current = false
      setStopBusy(false)
    }
  }

  async function checkStop() {
    const quoteId = selectedQuote
    if (!stopStatus || stopBusy || stopInFlight.current || !QUOTE_ID.test(quoteId)) return
    stopInFlight.current = true
    setStopBusy(true)
    const task = new AbortController()
    try {
      const result = await stopStatus(quoteId, task.signal)
      if (result.state === 'not_cancelled' && Object.hasOwn(verifiedStops, quoteId)) {
        // A recorded stop never reverts; keep the verified answer.
        setStopNotice({ quote: quoteId, text: verifiedStops[quoteId] })
      } else {
        const text = stopNotice(result)
        if (result.state !== 'not_cancelled') setVerifiedStops(current => ({ ...current, [quoteId]: text }))
        setStopNotice({ quote: quoteId, text })
      }
    } catch {
      setStopNotice({ quote: quoteId, text: Object.hasOwn(verifiedStops, quoteId)
        ? verifiedStops[quoteId] + ' (Status refresh failed just now; the stop confirmed earlier still stands.)'
        : 'Stop status is unavailable right now. If you pressed Stop earlier, it is not yet confirmed.' })
    } finally {
      stopInFlight.current = false
      setStopBusy(false)
    }
  }

  const selectedDownload = downloadId.trim().toLowerCase()
  // The one way to change the download quote, typed or by the shortcut.
  function selectDownloadQuote(value: string) {
    setDownloadId(value)
    downloadSlot.current?.select(value)
  }
  const downloadBusy = downloadView.busy
  const downloadNotice = downloadView.notice && downloadView.notice.quote === selectedDownload ? downloadView.notice : null
  const downloaded = downloadView.video && downloadView.video.quote === selectedDownload ? downloadView.video : null
  function downloadVideo() {
    if (!download || downloadBusy || !QUOTE_ID.test(selectedDownload)) return
    void downloadSlot.current?.start()
  }

  // ChatGPT 5.2.1 v5: a held Enter key auto-repeats; a repeat must never turn
  // the arming press into the confirming one. A fresh press is required.
  function ignoreRepeatedKeys(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.repeat && (event.key === 'Enter' || event.key === ' ')) event.preventDefault()
  }

  const ledger = quoteConnection?.ledger
  const ledgerMode = !!ledger
  const readiness = buildView?.readiness ?? null
  const holding = quote && ledgerHold?.quote === quote.id ? ledgerHold.preview : null
  const account = buildView?.account ?? null
  const short = holding && account?.quote?.id === quote?.id ? !!account?.quote?.shortCents : false
  function prepareAnother() {
    setRedo(null)
    invalidate()
    setApproval('idle')
  }
  const duration = shots.reduce((total, shot) => total + shot.duration_s, 0)
  function startRedo(build: Pick<Build, 'id' | 'film'>) {
    prepareAnother()
    setRedo({ id: build.id, film: build.film })
  }
  const redoForm = redo && <LongVideoRedo key={redo.id} film={redo.film} busy={busy} addImage={ledger?.addImage} locked={approval !== 'idle'} onQuote={body => void requestRedo(body)}
        onChange={invalidate} oldPrompt={oldPrompts ? async position => (await oldPrompts(redo.id, new AbortController().signal))[position - 1] : undefined} onCancel={() => { invalidate(); setRedo(null) }} />
  const editor = <form onSubmit={requestEstimate} aria-busy={busy || approval === 'busy'}>
        <fieldset disabled={approval !== 'idle'}>
        {quoteConnection && <label>Fal model{' '}
          <select value={model} onChange={event => changeModel(event.target.value as FalQuoteModel)}>
            <option value="happywan-720p">{FAL_QUOTE_MODELS['happywan-720p'].label}</option>
            <option value="wan26-720p">{FAL_QUOTE_MODELS['wan26-720p'].label}</option>
            {quoteConnection.fixture && <option value="wan27-720p-fixture">{FAL_QUOTE_MODELS['wan27-720p-fixture'].label}</option>}
          </select>
        </label>}
        {happy && <><label>Sound{' '}
          <select value={sound} onChange={event => { invalidate(); setSound(event.target.value as Sound) }}>
            {(Object.keys(SOUNDS) as Sound[]).map(k => <option key={k} value={k}>{SOUNDS[k]}</option>)}
          </select>
        </label>
        {sound === 'scene' && <p className="muted">The model is asked for no music. It may not always follow that.</p>}</>}
        <label htmlFor="lv-brief">{pages ? 'Look and style for every shot (optional)' : 'Shared visual brief (optional)'}</label>
        <textarea id="lv-brief" value={sharedBrief} maxLength={20000}
          onChange={event => { invalidate(); setBrief(event.target.value) }}
          placeholder="Describe the look and continuity to carry across every shot." />
        <label htmlFor="lv-pasted">Paste shot prompts (one per line)</label>
        <textarea id="lv-pasted" value={pasted} maxLength={256 * 1024} onChange={event => setPasted(event.target.value)} />
        <button type="button" className="secondary" disabled={!pasted.trim()} onClick={importShots}>Add pasted shots</button>
        <ol aria-label="Ordered shot plan">
          {shots.map((shot, index) => (
            <li key={shot.id}>
              <fieldset>
                <legend>Shot {index + 1}</legend>
                <label htmlFor={'lv-prompt-' + shot.id}>Shot {index + 1} prompt</label>
                <textarea id={'lv-prompt-' + shot.id} value={shot.prompt} maxLength={20000}
                  onChange={event => changeShots(shots.map(row => row.id === shot.id ? { ...row, prompt: event.target.value } : row))} />
                <div className="long-video-shot-tools">
                  <label>Shot {index + 1} duration{' '}
                    <select value={shot.duration_s}
                      onChange={event => changeShots(shots.map(row => row.id === shot.id ? { ...row, duration_s: Number(event.target.value) } : row))}>
                      {lengths.map(seconds => <option key={seconds} value={seconds}>{seconds} seconds</option>)}
                    </select>
                  </label>
                  <button type="button" className="secondary" aria-label={'Move shot ' + (index + 1) + ' up'} disabled={!index}
                    onClick={() => changeShots(moveDraftShot(shots, index, index - 1))}>Move up</button>
                  <button type="button" className="secondary" aria-label={'Move shot ' + (index + 1) + ' down'} disabled={index === shots.length - 1}
                    onClick={() => changeShots(moveDraftShot(shots, index, index + 1))}>Move down</button>
                  <button type="button" className="secondary" aria-label={'Remove shot ' + (index + 1)} disabled={shots.length === 1}
                    onClick={() => changeShots(shots.filter(row => row.id !== shot.id))}>Remove</button>
                </div>
                {happy && ledger?.addImage && <LongVideoShotImages label={'Shot ' + (index + 1)} images={shot.images ?? []} add={ledger.addImage}
                  onImages={apply => { invalidate(); setShots(now => now.map(row => row.id === shot.id ? { ...row, images: apply(row.images ?? []) } : row)) }} />}
              </fieldset>
            </li>
          ))}
        </ol>
        <div className="actions">
          <button type="button" className="secondary" disabled={shots.length >= MAX_DRAFT_SHOTS}
            onClick={() => changeShots([...shots, newShot({ prompt: '', duration_s: 10 })])}>Add a shot</button>
          <span>{shots.length} {shots.length === 1 ? 'shot' : 'shots'} · {duration} seconds</span>
          <button type="submit" className="primary" disabled={busy}>{busy ? 'Checking…' : quoteConnection ? 'Get exact quote' : 'Get server estimate'}</button>
        </div>
        </fieldset>
      </form>
  const quotePanel = <>
      {notice ? <p role="status">{notice}</p> : null}
      {pages?.films && refused && notice === refused.text && <StudioReleaseItems films={pages.films} cause={refused.cause} />}
      {preview ? <section className="long-video-preview" aria-label="Server estimate" aria-live="polite">
        <h3>Estimated render cost: {usd(preview.estimated_cents)}</h3>
        {quote && <p>Model: {FAL_QUOTE_MODELS[quote.model_id].label}. Quote ID: {quote.id}</p>}
        <p>{preview.duration_s} seconds · {approval === 'reserved' ? (ledgerMode ? 'Approved' : 'Budget reserved') : 'Not billed'} · Expires <time dateTime={new Date(preview.expires).toISOString()}>
          {new Date(preview.expires).toLocaleTimeString()}
        </time></p>
        {quote?.film ? <>
          <p>{quote.film.length} shots, {quote.film.reduce((n, p) => n + p.seconds, 0)} seconds{quote.silent ? ', silent' : ''}. You pay only for the {quote.shots.length} new {quote.shots.length === 1 ? 'shot' : 'shots'}.</p>
          <ol>{quote.film.map((place, i) => <li key={i}>Shot {i + 1}: {place.seconds} seconds, {place.shot === null
            ? 'reused, $0.00' : 'new, ' + usd(quote.shots[place.shot - 1].estimated_cents)}</li>)}</ol>
        </> : <ol>{preview.shots.map(shot => <li key={shot.position}>Shot {shot.position}: {shot.duration_s} seconds, {usd(shot.estimated_cents)}{quote?.images?.[shot.position - 1]
          ? `, ${quote.images[shot.position - 1]} reference ${quote.images[shot.position - 1] === 1 ? 'image' : 'images'}` : ''}</li>)}</ol>}
        {quote && approval === 'idle' && !quoteConnection?.ledger &&
          <button type="button" className="primary" onClick={approveCurrentQuote}>Approve quote</button>}
        {quote && approval === 'idle' && ledgerMode && !holding &&
          <button type="button" className="primary" onClick={reviewLedgerHold} disabled={busy}>
            {busy ? 'Getting the maximum price…' : 'Get the maximum price'}</button>}
        {holding && <div className="long-video-ledger" aria-label="Build approval">
          <h4>Most this video can cost: {usd(holding.maxChargeCents)}</h4>
          <p>{holding.shotCount} {quote?.film ? 'new ' : ''}{holding.shotCount === 1 ? 'shot' : 'shots'} · {holding.shotSeconds} seconds. This amount is held while the video is built. You pay what Fal charges, up to this maximum. Today’s price is not guaranteed; if it rises above the maximum, the build stops.</p>
          {holding.basis && <details><summary>What this amount rests on</summary><ul>{holding.basis.map(line => <li key={line}>{line}</li>)}</ul></details>}
          {short && account && approval === 'idle' && <p role="status">{LEDGER_REASONS.insufficient_capacity} {shortText(account)}</p>}
          {readiness?.keyEnds && approval === 'idle' && <p role="status">{keyEndsText(readiness.keyEnds)}</p>}
          {readiness && readiness.state !== 'ready' && approval === 'idle' && <p role="status">{readinessText(readiness)}</p>}
          {(approval === 'idle' || approval === 'busy') && <button type="button" className="primary" onClick={buildVideo}
            disabled={approval === 'busy' || busy || (readiness !== null && readiness.state !== 'ready') || short}>
            {approval === 'busy' ? 'Starting…' : 'Build Video'}</button>}
        </div>}
        {!ledgerMode && quote && approval === 'reserved' && stop &&
          <button type="button" onClick={() => { setStopId(quote.id); setStopArmed(false); armedQuote.current = '' }}>
            Stop this plan…</button>}
        {!ledgerMode && quote && approval === 'reserved' && download &&
          <button type="button" onClick={() => selectDownloadQuote(quote.id)}>
            Download this video…</button>}
      </section> : null}
  </>
  const anotherButton = ledgerMode && approval === 'reserved' &&
        <button type="button" className="secondary" onClick={prepareAnother}>Prepare another video</button>
  const moneyPanel = ledgerMode && buildView && <LongVideoMoney account={buildView.account} lastRead={buildView.lastRead} build={buildView.build} />
  const onStop = stop ? (id: string) => { setStopId(id); setStopArmed(false); armedQuote.current = '' } : undefined
  const canRedo = approval === 'idle' || approval === 'reserved'
  const refresh = () => buildWatch.current?.refresh()
  const buildsPanel = ledgerMode && buildView && <LongVideoBuilds view={buildView} own={quote?.id ?? null} playBusy={downloadBusy}
    onRefresh={refresh} onChoose={id => buildWatch.current?.choose(id)} onStop={onStop} onRedo={canRedo ? startRedo : undefined}
    onPlay={download ? id => { selectDownloadQuote(id); void downloadSlot.current?.start() } : undefined} />
  const stopPanel = stop && (!ledgerMode || stopId) ? <section className="long-video-stop" aria-labelledby="long-video-stop-heading">
        <h3 id="long-video-stop-heading">Stop an approved plan</h3>
        <p>After the stop, no new shots are claimed. A shot that had already passed the stop check may still be submitted; any charge is settled from Fal’s records.</p>
        {!ledgerMode && <label>Quote ID{' '}
          <input value={stopId} spellCheck={false} autoComplete="off" disabled={stopBusy}
            onChange={event => { setStopId(event.target.value); setStopArmed(false); armedQuote.current = '' }} />
        </label>}{' '}
        <button type="button" className={stopArmed ? 'danger' : undefined} onClick={stopPlan}
          onKeyDown={ignoreRepeatedKeys}
          disabled={stopBusy || !QUOTE_ID.test(selectedQuote)}>
          {stopBusy ? 'Stopping…' : stopArmed ? 'Confirm stop' : 'Stop rendering'}</button>
        {stopArmed && <button type="button" onClick={() => { setStopArmed(false); armedQuote.current = '' }}>Don’t send stop</button>}
        {!ledgerMode && stopStatus && <button type="button" onClick={checkStop}
          disabled={stopBusy || !QUOTE_ID.test(stopId.trim().toLowerCase())}>Check stop status</button>}
        {stopNoticeFor && stopNoticeFor.quote === selectedQuote ? <p role="status">{stopNoticeFor.text}</p> : null}
      </section> : null
  // Release 5.4: the pages. Everything above stays the one owner of quotes, approvals and builds.
  if (pages && ledger) return <div className="long-video studio-pages"><StudioPages {...pages} projectName={projectName} projectId={ledger.projectId} editor={editor} redoForm={redoForm}
    redoing={redo?.id ?? null} onStartRedo={startRedo} onLeaveRedo={prepareAnother} quotePanel={quotePanel} anotherButton={anotherButton} moneyPanel={moneyPanel}
    stopPanel={stopPanel} buildView={buildView} ownQuote={quote?.id ?? null} onRefresh={refresh} onStop={onStop} approval={approval} shots={shots.length} seconds={duration}
    onReadBuild={ledger.status} onDownload={download} onClose={onClose} /></div>
  return <div className="dashboard long-video">
    <section className="panel full" aria-labelledby="long-video-heading">
      <div className="panel-heading">
        <h2 id="long-video-heading">Long Video</h2>
        <button type="button" className="secondary" disabled={approval === 'busy'} onClick={onClose}>Back to single-clip Studio</button>
      </div>
      <p className="muted">Project: {projectName}. Drafts are kept only while this screen is open.</p>
      <p className="demo-flag">{ledgerMode
        ? 'Prepare the video, check the maximum price, then select Build Video once. It keeps going if you close this page.'
        : quoteConnection
        ? 'Approving an exact quote reserves budget. This screen does not start rendering.'
        : 'Draft and estimate only. Nothing here approves, reserves or starts a render.'}</p>
      <p><strong>Fal only</strong>{!quoteConnection && ' · Wan 2.6, 720p preview profile.'}</p>
      {redo ? redoForm : editor}
      {quotePanel}
      {anotherButton}
      {moneyPanel}
      {buildsPanel}
      {stopPanel}
      {download && (!ledgerMode || selectedDownload) ? <section className="long-video-download" aria-labelledby="long-video-download-heading">
        <h3 id="long-video-download-heading">{ledgerMode ? 'Finished video' : 'Download a finished video'}</h3>
        {!ledgerMode && <><p>Available once every shot is settled and the final video is assembled. Only the project owner can download it.</p>
        <label>Quote ID{' '}
          <input value={downloadId} spellCheck={false} autoComplete="off" disabled={downloadBusy}
            onChange={event => selectDownloadQuote(event.target.value)} />
        </label>{' '}
        <button type="button" onClick={downloadVideo} disabled={downloadBusy || !QUOTE_ID.test(selectedDownload)}>
          {downloadBusy ? 'Downloading…' : 'Get video'}</button></>}
        {ledgerMode && downloadBusy && <p role="status">Getting the video…</p>}
        {downloadNotice ? <p role="status">{downloadNotice.text}</p> : null}
        {downloaded ? <div className="long-video-result">
          <video controls preload="metadata" src={downloaded.url} aria-label="Finished long video" />
          <p><a href={downloaded.url} download={'long-video-' + downloaded.quote + '.mp4'}>Save MP4</a></p>
        </div> : null}
      </section> : null}
      <StudioSpending {...billing} />
    </section>
  </div>
}
