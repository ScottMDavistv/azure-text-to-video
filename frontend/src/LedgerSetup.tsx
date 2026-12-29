import { useCallback, useEffect, useRef, useState } from 'react'
import type { LedgerSetupStatus, LedgerSetupStep as OwnerStep, SetupPreview, SetupResult } from './secureJourney.mjs'
import { VideoApiError } from './secureJourney.mjs'
import { checkProgress, confirmResume, previewResume, runCheck } from './ledgerResume.mjs'

// R184 P11 (12-22): the owner's capacity-ledger setup. Each step is previewed (nothing is written),
// then confirmed once with a fresh Microsoft owner sign-in; the writer checks that the confirmation
// matches what was shown. Nothing here renders, spends or sends to Fal.

// A deposit is confirmed on the long-video page, next to the money it adds to.
type LedgerSetupStep = Exclude<OwnerStep, 'record-deposit'>
type Api = {
  status: (signal: AbortSignal) => Promise<LedgerSetupStatus>
  preview: (step: OwnerStep, args: Record<string, unknown>, signal: AbortSignal) => Promise<SetupPreview>
  run: (step: OwnerStep, args: Record<string, unknown>, preview: SetupPreview, signal: AbortSignal) => Promise<SetupResult>
  stop: (signal: AbortSignal) => Promise<'stopped' | 'stop_pending_confirmation'>
}

const TITLES: Record<LedgerSetupStep, string> = {
  'record-cutover': '1. Record the cutover',
  'record-pilot-scope': '2. Record the pilot scope',
  'freeze-for-baseline': '3. Freeze for the baseline',
  'cancel-freeze': 'Cancel the freeze',
  'quiet-period-start': '4. Set the baseline (after at least 60 minutes)',
  'activation-challenge': '5. Start an activation check',
  'record-activation': '6. Record the activation',
  resume: '7. Resume (after a re-verify check)',
  'revoke-activation': 'Change model A: end the current activation',
  'record-render-policy': 'Change model B: approve the new models',
}

const HELP: Record<LedgerSetupStep, string> = {
  'record-cutover': 'Records the key inventory and any older Fal work still to be paid for. For the fresh pilot team the older work is $0.',
  'record-pilot-scope': 'The pilot team, its three read keys, the funded amount and the approved render key policy. Paste the scope document Claude prepared.',
  'freeze-for-baseline': 'Stops admission and dispatch and starts the observation window. The balance must stay the same for at least 60 minutes.',
  'cancel-freeze': 'Ends the current freeze without setting a baseline.',
  'quiet-period-start': 'Sets the baseline from the frozen balance. Intake stays stopped until Resume.',
  'activation-challenge': 'Opens a 15-minute check for the render key. The render and collector jobs find it and complete it by themselves.',
  'record-activation': 'Records the render key after both attestations, with what Fal’s dashboard shows for its model and IP limits.',
  resume: 'Re-opens admission after a re-verify check of the active render key.',
  'revoke-activation': 'Ends the current render key’s activation. Stop the ledger first. Nothing can be sent until a new key is activated.',
  'record-render-policy': 'Sets which Fal models the next render key may use. Only the model list changes. Needs both stops, no plan in progress and no active activation.',
}

const REASONS: Record<string, string> = {
  account_missing: 'The ledger has not been created yet.',
  cutover_recorded: 'The cutover is already recorded.',
  cutover_missing: 'Record the cutover first.',
  legacy_exposure_unknown: 'The inventory must be marked complete.',
  scope_exists: 'The pilot scope is already recorded (it cannot be changed).',
  scope_record_invalid: 'The scope document was refused: check the keys, permissions and render policy.',
  scope_missing: 'Record the pilot scope first.',
  not_idle: 'Stop the ledger first, and wait until no plan is in progress.',
  not_stopped: 'Stop the ledger first.',
  attempt_open: 'A send is still open. Wait and refresh the status.',
  freeze_active: 'A freeze is already active.',
  freeze_missing: 'There is no active freeze.',
  freeze_stale: 'That freeze is no longer the current one.',
  freeze_broken: 'The freeze was broken (a missed reading or a balance change). Cancel it and freeze again.',
  observation_incomplete: 'The observation window is not complete yet (at least 60 minutes of steady readings, the last within 2 minutes).',
  corroboration_missing: 'The collector has not published its empty-scan evidence for this freeze yet.',
  funding_mismatch: 'The frozen balance does not equal the funded amount in the scope.',
  work_open: 'There is open work in the ledger.',
  baseline_already_set: 'The baseline is already set.',
  not_ready: 'The baseline must be set first.',
  activation_exists: 'An activation already exists.',
  activation_missing: 'There is no active activation.',
  activation_invalid: 'The activation checks failed (key, policy, dashboard limits or expiry).',
  challenge_stale: 'The check has expired or was replaced. Start a new one.',
  evidence_incomplete: 'A balance reading is still under way. Wait a few seconds and try again.',
  confirm_mismatch: 'The ledger changed since the preview. Preview again.',
  owner_token_stale: 'Your sign-in for this step expired. Confirm again.',
  owner_token_used: 'That sign-in was already used. Confirm again.',
  operation_conflict: 'This step was already sent with different details.',
  invalid_request: 'The details for this step were not accepted.',
}

function problem(cause: unknown, fallback: string) {
  // Record a fixed reason label, never the server's message or response body.
  const code = cause instanceof VideoApiError && cause.code && Object.hasOwn(REASONS, cause.code) ? cause.code : 'unclassified'
  try { console.info('r184.ui_reason', { reason: code, status: cause instanceof VideoApiError ? cause.status : 0 }) } catch { /* telemetry only */ }
  if (cause instanceof VideoApiError && cause.code) return REASONS[cause.code] ?? `${fallback} (${cause.code.replace(/_/g, ' ')})`
  // 12-22 (Scott): never a bare message - say what answered and how, so a failure can be traced
  if (cause instanceof VideoApiError) return `${fallback} (HTTP ${cause.status || 'no answer'}: ${String(cause.message).slice(0, 160)})`
  if (cause instanceof Error) return `${fallback} (${cause.message.slice(0, 160)})`
  return fallback
}

function list(text: string) {
  return [...new Set(text.split(/[\s,]+/).map(s => s.trim()).filter(Boolean))].sort()
}

async function sha256Text(text: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('')
}

// ChatGPT P11 H1: the owner reads the team name and the render key's ID (never the secret) off the
// same dashboard page as the screenshot; only their fingerprints leave the browser, in the ledger's form.
async function teamFingerprint(username: string) {
  return 'fal-' + (await sha256Text(username.trim())).slice(0, 24)
}

async function keyFingerprint(keyId: string) {
  return sha256Text(keyId.trim())
}

async function sha256Hex(file: File) {
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('')
}

const HAPPYWAN_MODELS = 'alibaba/happy-wan/reference-to-video, alibaba/happy-wan/text-to-video'

export default function LedgerSetup({ projectName, api, onClose }: { projectName: string; api: Api; onClose: () => void }) {
  const [status, setStatus] = useState<LedgerSetupStatus | null>(null)
  const [notice, setNotice] = useState('')
  const [statusNotice, setStatusNotice] = useState('')
  const [lastRefresh, setLastRefresh] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const statusTask = useRef<AbortController | null>(null)
  const statusErrorShown = useRef(false)
  const [busy, setBusy] = useState(false)
  const [step, setStep] = useState<LedgerSetupStep>('record-cutover')
  const [pending, setPending] = useState<{ step: LedgerSetupStep; args: Record<string, unknown>; preview: SetupPreview } | null>(null)
  // step inputs
  const [inventory, setInventory] = useState('')
  const [complete, setComplete] = useState(false)
  const [scopeText, setScopeText] = useState('')
  const [purpose, setPurpose] = useState<'activate' | 'reverify' | 'replace'>('activate')
  const [resume, setResume] = useState<{ phase: 'checking' | 'ready' | 'sending'; text: string; id?: string; preview?: SetupPreview } | null>(null)
  const resumeTask = useRef<AbortController | null>(null)
  const [endpoints, setEndpoints] = useState(HAPPYWAN_MODELS)
  const [ips, setIps] = useState('')
  const [shot, setShot] = useState('')
  const [policyIps, setPolicyIps] = useState('')
  const [team, setTeam] = useState('')
  const [keyId, setKeyId] = useState('')
  const task = useRef<AbortController | null>(null)

  // Only retry the read-only status request; never repeat a Preview/Confirm/Stop.
  // Status errors stay separate from action outcomes (a later read must not erase
  // an unknown write warning). A successful read clears just the stale status error.
  const refresh = useCallback(async () => {
    statusTask.current?.abort()
    const t = new AbortController()
    statusTask.current = t
    setRefreshing(true)
    try {
      for (let attempt = 1; attempt <= 3; attempt += 1) {
        try {
          const read = await api.status(t.signal)
          if (t.signal.aborted || statusTask.current !== t) return
          setStatus(read)
          const cleared = statusErrorShown.current
          statusErrorShown.current = false
          setStatusNotice('')
          const at = new Date().toISOString()
          setLastRefresh(at)
          try { console.info('r184.status_refresh', { outcome: 'success', attempt, refreshed_at: at, stale_error_cleared: cleared }) } catch { /* telemetry only */ }
          return
        } catch (cause) {
          if (t.signal.aborted || statusTask.current !== t) return
          const statusCode = cause instanceof VideoApiError ? cause.status : 0
          statusErrorShown.current = true
          const retryable = statusCode === 0 || statusCode === 503 || statusCode === 502 || statusCode === 504
          try { console.info('r184.status_refresh', { outcome: 'failed', attempt, status: statusCode, retryable, state: retryable ? 'possibly_waking' : 'refused' }) } catch { /* telemetry only */ }
          if (!retryable || attempt === 3) {
            setStatusNotice(problem(cause, 'The ledger status could not be read.'))
            return
          }
          setStatusNotice(`The API may be waking up. Retrying the read (${attempt + 1} of 3)…`)
          await new Promise<void>(resolve => setTimeout(resolve, 1000 * attempt))
          if (t.signal.aborted) return
        }
      }
    } finally {
      if (statusTask.current === t) { statusTask.current = null; setRefreshing(false) }
    }
  }, [api])
  useEffect(() => {
    // the first read starts from a timer, not in the effect body (react-hooks/set-state-in-effect)
    const first = setTimeout(() => void refresh(), 0)
    return () => { clearTimeout(first); statusTask.current?.abort() }
  }, [refresh])
  useEffect(() => () => { task.current?.abort(); resumeTask.current?.abort() }, [])

  async function args(): Promise<Record<string, unknown> | null> {
    switch (step) {
      case 'record-cutover':
        if (!inventory.trim()) { setNotice('Enter the inventory digest.'); return null }
        if (!complete) { setNotice('The cutover needs a complete key inventory.'); return null }
        return { legacy_exposure_nano: 0, inventory_digest: inventory.trim(), inventory_complete: complete }
      case 'record-pilot-scope':
        try {
          const scope = JSON.parse(scopeText)
          if (!scope || typeof scope !== 'object' || Array.isArray(scope)) throw new Error('not an object')
          return { scope }
        } catch {
          setNotice('The scope document is not valid JSON.')
          return null
        }
      case 'freeze-for-baseline':
        return {}
      case 'cancel-freeze':
      case 'quiet-period-start':
        if (!status?.freeze?.freezeId) { setNotice('There is no active freeze.'); return null }
        return { freeze_id: status.freeze.freezeId }
      case 'revoke-activation':
        if (!status?.activation?.activationId) { setNotice('There is no active activation.'); return null }
        return { activation_id: status.activation.activationId.replace(/^activation:/, '') }
      case 'record-render-policy':
        if (!list(endpoints).length || !list(policyIps).length) { setNotice('Enter the models and the IP address.'); return null }
        return { approved_render: { endpoints: list(endpoints), egressIps: list(policyIps),
          permissions: ['models:requests:submit'], maxLifetimeDays: 30 } }
      case 'activation-challenge':
        return { purpose }
      case 'record-activation':
        if (!status?.check) { setNotice('There is no open check. Start an activation check first.'); return null }
        if (!/^[0-9a-f]{64}$/.test(shot) || !list(ips).length || !team.trim() || !keyId.trim()) {
          setNotice('Enter the team and key ID, the dashboard IP allowlist and the dashboard screenshot.')
          return null
        }
        return { challenge_id: status.check.challengeId, ...(status.check.purpose === 'replace' && status?.activation?.activationId
          ? { replaces: 'activation:' + status.activation.activationId.replace(/^activation:/, '') } : {}),
          dashboard_endpoints: list(endpoints), dashboard_ips: list(ips),
          dashboard_evidence_sha256: shot, dashboard_team_fp: await teamFingerprint(team),
          dashboard_key_id_fp: await keyFingerprint(keyId) }
      case 'resume':
        if (!status?.check) { setNotice('There is no open check. Use “Resume the ledger” above.'); return null }
        return { challenge_id: status.check.challengeId }
    }
  }

  async function preview() {
    const a = await args()
    if (!a || busy) return
    const t = new AbortController()
    task.current = t
    setBusy(true)
    setNotice('')
    setPending(null)
    try {
      const p = await api.preview(step, a, t.signal)
      if (!t.signal.aborted) setPending({ step, args: a, preview: p })
    } catch (cause) {
      if (!t.signal.aborted) setNotice(problem(cause, 'The preview was not confirmed. Nothing was recorded.'))
    } finally {
      if (task.current === t) { task.current = null; setBusy(false) }
    }
  }

  async function confirm() {
    if (!pending || busy) return
    const t = new AbortController()
    task.current = t
    setBusy(true)
    setNotice('')
    try {
      const r = await api.run(pending.step, pending.args, pending.preview, t.signal)
      if (t.signal.aborted) return
      if (r.state === 'committed') {
        setNotice(`Recorded: ${TITLES[pending.step].replace(/^\d\. /, '')}.`)
      } else {
        setNotice('The step was sent but the ledger has not confirmed it yet. Do not send it again; refresh the status first.')
      }
      setPending(null)
      // Not awaited: the retrying status read must never hold `busy`, which disables Stop.
      void refresh()
    } catch (cause) {
      if (!t.signal.aborted) {
        setNotice(problem(cause, 'The step was not confirmed. Refresh the status before doing anything else.'))
        setPending(null)
      }
    } finally {
      if (task.current === t) { task.current = null; setBusy(false) }
    }
  }

  // 5.3: Resume in two clicks and two sign-ins, with nothing to copy. The first opens a check that the jobs
  // complete by themselves; the second sends exactly the Resume shown. It never runs without both clicks.
  async function startResume() {
    if (busy || resumeTask.current) return
    const t = resumeTask.current = new AbortController()
    const say = (text: string | null) => { if (!t.signal.aborted && text) setResume({ phase: 'checking', text }) }
    setNotice('')
    setResume({ phase: 'checking', text: 'Starting the key check…' })
    try {
      const id = await runCheck(api, { signal: t.signal, onProgress: say })
      const ready = await previewResume(api, id, { signal: t.signal })
      if (!t.signal.aborted) setResume({ phase: 'ready', text: 'Both key checks are done. The ledger is ready to resume.', id, preview: ready })
    } catch (cause) {
      if (!t.signal.aborted) { setResume(null); setNotice(problem(cause, 'The ledger was not resumed.')) }
    } finally {
      if (resumeTask.current === t) resumeTask.current = null
      void refresh()
    }
  }

  async function sendResume() {
    if (busy || resumeTask.current || resume?.phase !== 'ready' || !resume.id || !resume.preview) return
    const { id, preview: shown } = resume
    const t = resumeTask.current = new AbortController()
    setNotice('')
    setResume({ phase: 'sending', text: 'Resuming…' })
    try {
      const r = await confirmResume(api, id, shown, { signal: t.signal,
        onProgress: text => { if (!t.signal.aborted && text) setResume({ phase: 'sending', text }) } })
      if (t.signal.aborted) return
      setResume(null)
      setNotice(r.state === 'committed' ? 'The ledger is open again.'
        : 'Resume was sent but is not confirmed yet. Refresh the status before doing anything else.')
    } catch (cause) {
      if (!t.signal.aborted) { setResume(null); setNotice(problem(cause, 'Resume was not confirmed. Refresh the status before doing anything else.')) }
    } finally {
      if (resumeTask.current === t) resumeTask.current = null
      void refresh()
    }
  }

  async function stop() {
    resumeTask.current?.abort()                    // a Stop always wins over a Resume under way
    resumeTask.current = null
    setResume(null)
    if (busy) return
    const t = new AbortController()
    setBusy(true)
    try {
      const s = await api.stop(t.signal)
      setNotice(s === 'stopped' ? 'The ledger is stopped (admission and dispatch).' : 'The stop was sent; refresh to confirm it.')
      void refresh()          // as above: Stop stays available for another try
    } catch (cause) {
      setNotice(problem(cause, 'The stop was not confirmed. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  const a = status?.account
  return (
    <section className="panel full" aria-labelledby="ledger-setup-heading">
      <div className="panel-heading">
        <h2 id="ledger-setup-heading">Ledger setup</h2>
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>Back to Studio</button>
      </div>
      <p className="muted">Project: {projectName}. Owner only. Each step is previewed first and needs your Microsoft sign-in to confirm. Nothing here renders or spends.</p>
      <div className="ledger-status" aria-label="Ledger status">
        {!status ? <p role="status">Reading the ledger status…</p> : !a ? <p>The ledger account has not been created yet.</p> : <>
          <p>Baseline {a.baselineSet ? 'set' : 'not set'} · admission {a.admissionStopped ? 'stopped' : 'open'} · dispatch {a.dispatchStopped ? 'stopped' : 'open'} · collector epoch {a.collectorEpoch}</p>
          <p>Cutover {status.cutover ? 'recorded' : 'not recorded'} · freeze {status.freeze?.freezeId ? `active since ${status.freeze.freezeAt}` : 'none'} · activation {status.activation ? `${status.activation.state}, expires ${status.activation.expiresAt}` : 'none'}</p>
        </>}
        {lastRefresh && <p className="muted">Last successful status read: {new Date(lastRefresh).toLocaleTimeString()}</p>}
        {statusNotice && <p role="status">{statusNotice}</p>}
        <button type="button" className="secondary" disabled={busy || refreshing} onClick={() => void refresh()}>{refreshing ? 'Reading status…' : 'Refresh status'}</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => void stop()}>Stop the ledger</button>
      </div>
      {a && status.activation?.state === 'active' && (a.admissionStopped || a.dispatchStopped || resume) &&
        <div className="ledger-resume" aria-label="Resume the ledger">
          <h3>Resume the ledger</h3>
          <p className="muted">Checks the render key, then opens the ledger for new builds. You sign in twice; there is nothing to copy.</p>
          {resume && <p role="status">{resume.text}</p>}
          {!resume && <button type="button" className="primary" disabled={busy} onClick={() => void startResume()}>Resume the ledger</button>}
          {resume?.phase === 'ready' && <>
            <details><summary>What you will confirm</summary><pre>{JSON.stringify(resume.preview?.values, null, 2)}</pre></details>
            <button type="button" className="primary" disabled={busy} onClick={() => void sendResume()}>Resume now</button>
          </>}
        </div>}
      <label htmlFor="ledger-step" className="eyebrow">Step</label>
      <select id="ledger-step" value={step} disabled={busy} onChange={e => { setStep(e.target.value as LedgerSetupStep); setPending(null); setNotice('') }}>
        {(Object.keys(TITLES) as LedgerSetupStep[]).map(s => <option key={s} value={s}>{TITLES[s]}</option>)}
      </select>
      <p className="muted">{HELP[step]}</p>
      {step === 'record-cutover' && <>
        <label htmlFor="ledger-inventory">Inventory digest</label>
        <input id="ledger-inventory" value={inventory} onChange={e => setInventory(e.target.value)} />
        <label><input type="checkbox" checked={complete} onChange={e => setComplete(e.target.checked)} /> The key inventory is complete</label>
      </>}
      {step === 'record-pilot-scope' && <>
        <label htmlFor="ledger-scope">Scope document (JSON)</label>
        <textarea id="ledger-scope" rows={10} value={scopeText} onChange={e => setScopeText(e.target.value)} />
      </>}
      {step === 'activation-challenge' && <>
        <label htmlFor="ledger-purpose">Purpose</label>
        <select id="ledger-purpose" value={purpose} onChange={e => setPurpose(e.target.value as typeof purpose)}>
          <option value="activate">activate (first time)</option>
          <option value="reverify">reverify (before Resume)</option>
          <option value="replace">replace (only when idle)</option>
        </select>
      </>}
      {step === 'record-render-policy' && <>
        <label htmlFor="ledger-models">Models the new render key may use</label>
        <textarea id="ledger-models" rows={2} value={endpoints} onChange={e => setEndpoints(e.target.value)} />
        <label htmlFor="ledger-policy-ips">IP address already approved (it cannot change)</label>
        <input id="ledger-policy-ips" value={policyIps} onChange={e => setPolicyIps(e.target.value)} />
      </>}
      {(step === 'record-activation' || step === 'resume') && <>
        <p role="status">{checkProgress(status?.check ?? null) ?? 'No check is open. Start one first.'}</p>
      </>}
      {step === 'record-activation' && <>
        <label htmlFor="ledger-endpoints">Allowed models shown in Fal’s dashboard</label>
        <input id="ledger-endpoints" value={endpoints} onChange={e => setEndpoints(e.target.value)} />
        <label htmlFor="ledger-ips">IP allowlist shown in Fal’s dashboard (comma separated)</label>
        <input id="ledger-ips" value={ips} onChange={e => setIps(e.target.value)} />
        <label htmlFor="ledger-team">Team name shown on that dashboard page</label>
        <input id="ledger-team" value={team} onChange={e => setTeam(e.target.value)} autoComplete="off" />
        <label htmlFor="ledger-key">Render key ID shown on that page (the ID, never the secret)</label>
        <input id="ledger-key" value={keyId} onChange={e => setKeyId(e.target.value)} autoComplete="off" />
        <label htmlFor="ledger-shot">Dashboard screenshot (only its fingerprint is sent)</label>
        <input id="ledger-shot" type="file" accept="image/*" onChange={async e => {
          const f = e.target.files?.[0]
          setShot(f ? await sha256Hex(f) : '')
        }} />
        {shot && <p className="muted">Screenshot fingerprint {shot.slice(0, 16)}…</p>}
      </>}
      <div>
        <button type="button" className="primary" disabled={busy} onClick={() => void preview()}>Preview this step</button>
      </div>
      {pending && pending.step === step && <div className="ledger-preview" aria-label="Step preview">
        <h3>What you will confirm</h3>
        <pre>{JSON.stringify(pending.preview.values, null, 2)}</pre>
        {pending.preview.attested && (() => {
          const d = (pending.preview.values as { dashboard?: { teamFp?: string; keyIdFp?: string } }).dashboard
          const same = d?.teamFp === pending.preview.attested.teamFp && d?.keyIdFp === pending.preview.attested.keyIdFp
          return <p role="note" className={same ? 'muted' : 'warning'}>
            {same ? 'The team and key you entered match the ones the jobs attested.'
              : 'The team or key you entered does not match the attested ones. The ledger will refuse this; check the dashboard page.'}
            {' '}Attested team {pending.preview.attested.teamFp ?? 'none'}, key {(pending.preview.attested.keyIdFp ?? 'none').slice(0, 16)}…
          </p>
        })()}
        <p className="muted">Confirmation {pending.preview.confirm.slice(0, 16)}…</p>
        <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>Confirm with owner sign-in</button>
      </div>}
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}
