import { useCallback, useEffect, useRef, useState } from 'react'
import type { LedgerSetupStatus, LedgerSetupStep, SetupPreview, SetupResult } from './secureJourney.mjs'
import { VideoApiError } from './secureJourney.mjs'
import { checkDone, checkProgress, confirmChecked, nextStep, previewChecked, runCheck } from './ledgerResume.mjs'

// R184 P11 (12-22): the owner's capacity-ledger setup. Each step is previewed (nothing is written),
// then confirmed once with a fresh Microsoft owner sign-in; the writer checks that the confirmation
// matches what was shown. Nothing here renders, spends or sends to Fal.

type Api = {
  status: (signal: AbortSignal) => Promise<LedgerSetupStatus>
  preview: (step: LedgerSetupStep, args: Record<string, unknown>, signal: AbortSignal) => Promise<SetupPreview>
  run: (step: LedgerSetupStep, args: Record<string, unknown>, preview: SetupPreview, signal: AbortSignal) => Promise<SetupResult>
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
  'accept-key-policy': 'Accept the key risk (once for each approved model list)',
}

const HELP: Record<LedgerSetupStep, string> = {
  'record-cutover': 'Records the key inventory and any older Fal work still to be paid for. For the fresh pilot team the older work is $0.',
  'record-pilot-scope': 'The pilot team, its three read keys, the funded amount and the approved render key policy. Paste the scope document Claude prepared.',
  'freeze-for-baseline': 'Stops admission and dispatch and starts the observation window. The balance must stay the same for at least 60 minutes.',
  'cancel-freeze': 'Ends the current freeze without setting a baseline.',
  'quiet-period-start': 'Sets the baseline from the frozen balance. Intake stays stopped until Resume.',
  'activation-challenge': 'Opens a 15-minute check for the render key. The render and collector jobs find it and complete it by themselves.',
  'record-activation': 'Records the render key after both jobs have checked it.',
  resume: 'Re-opens admission after a re-verify check of the active render key.',
  'revoke-activation': 'Ends the current render key’s activation. Stop the ledger first. Nothing can be sent until a new key is activated.',
  'record-render-policy': 'Sets which Fal models the next render key may use. Only the model list changes. Needs both stops, no plan in progress and no active activation.',
  'accept-key-policy': 'Fal does not report which models or addresses a key is limited to, so nothing can check it. You accept that once for the approved list.',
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
  activation_invalid: 'The key check failed: the key, its permission or its expiry is not what was approved.',
  activation_mismatch: 'The key was approved for a different list of models. End it and turn on a new key.',
  format_not_enabled: 'Accept the key risk first. It also confirms that there is no way back to a release before 5.4.',
  policy_not_accepted: 'Accept the key risk for the approved model list first.',
  policy_already_accepted: 'The key risk is already accepted for this model list.',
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

const HAPPYWAN_MODELS = 'alibaba/happy-wan/reference-to-video, alibaba/happy-wan/text-to-video'

// One thing at a time: check, show, confirm. ``step`` and ``args`` are exactly what the confirmation sends.
type Guided = { phase: 'checking' | 'ready' | 'sending'; text: string; step: LedgerSetupStep; args?: Record<string, unknown>; preview?: SetupPreview }
const DONE: Partial<Record<LedgerSetupStep, string>> = { resume: 'The ledger is open again.', 'record-activation': 'The new key is on. Resume the ledger to use it.',
  'accept-key-policy': 'Accepted. You are asked again only if the approved model list changes.', 'revoke-activation': 'The old key is off.' }

const NEXT = {
  none: { title: 'Ledger setup', text: 'Open the steps below to set up the ledger.', button: '' },
  baseline: { title: 'Ledger setup', text: 'The balance is not set yet. Continue with the steps below.', button: '' },
  open: { title: 'The ledger is open', text: 'Nothing to do. Videos can be built.', button: '' },
  resume: { title: 'Resume the ledger', text: 'Checks the render key, then opens the ledger for new builds. You sign in twice; there is nothing to copy.', button: 'Resume the ledger' },
  stop: { title: 'The render key has ended', text: 'Stop the ledger first. Then you can turn on a new key.', button: '' },
  'end-key': { title: 'The render key has ended', text: 'End it in the ledger, so a new key can be turned on.', button: 'End this key' },
  accept: { title: 'Accept the key risk', text: 'Asked once for each approved list of models. It replaces the screenshot.', button: 'Read and accept' },
  'new-key': { title: 'Turn on a new render key', text: 'You sign in twice; there is nothing to copy into this page.', button: 'Turn on the new key' },
} as const
const CONFIRM: Partial<Record<LedgerSetupStep, string>> = { resume: 'Resume now', 'record-activation': 'Turn it on', 'accept-key-policy': 'I accept', 'revoke-activation': 'End this key' }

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
  const [resume, setResume] = useState<Guided | null>(null)
  const resumeTask = useRef<AbortController | null>(null)
  const [endpoints, setEndpoints] = useState(HAPPYWAN_MODELS)
  const [policyIps, setPolicyIps] = useState('')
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

  const activationArgs = (id: string, why: string) => ({ challenge_id: id, ...(why === 'replace' && status?.activation?.activationId
    ? { replaces: 'activation:' + status.activation.activationId.replace(/^activation:/, '') } : {}) })

  function args(): Record<string, unknown> | null {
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
        return activationArgs(status.check.challengeId, status.check.purpose)
      case 'accept-key-policy':
        return {}
      case 'resume':
        if (!status?.check) { setNotice('There is no open check. Use “Resume the ledger” above.'); return null }
        return { challenge_id: status.check.challengeId }
    }
  }

  async function preview() {
    const a = args()
    if (!a || busy) return
    const t = new AbortController()
    task.current = t
    setBusy(true)
    setNotice('')
    setPending(null)
    try {
      // 5.5 (R253): while a check is open its answer changes by itself, so this waits for it instead of showing a mismatch
      const checks = step === 'record-activation' || step === 'resume'
      if (checks) await checkDone(api, String(a.challenge_id), { signal: t.signal, onProgress: text => { if (!t.signal.aborted && text) setNotice('Checking. ' + text) } })
      const p = await (checks ? previewChecked(api, step, a, { signal: t.signal }) : api.preview(step, a, t.signal))
      if (checks && !t.signal.aborted) setNotice('')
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

  // 5.3 and 5.4: with nothing to copy. A first click opens a check, when one is needed, that the jobs complete by
  // themselves; the second sends exactly the step shown. Nothing is recorded without both clicks and a sign-in.
  async function startGuided(what: 'resume' | 'new-key' | 'accept' | 'end-key') {
    if (busy || resumeTask.current) return
    const t = resumeTask.current = new AbortController()
    const goal: LedgerSetupStep = what === 'resume' ? 'resume' : what === 'new-key' ? 'record-activation'
      : what === 'accept' ? 'accept-key-policy' : 'revoke-activation'
    const say = (text: string | null) => { if (!t.signal.aborted && text) setResume({ phase: 'checking', text, step: goal }) }
    setNotice('')
    say(what === 'resume' || what === 'new-key' ? 'Starting the key check…' : 'Reading what you will confirm…')
    try {
      let sending: Record<string, unknown> = {}
      if (what === 'end-key') sending = { activation_id: (status?.activation?.activationId ?? '').replace(/^activation:/, '') }
      if (what === 'resume' || what === 'new-key') {
        const purpose = what === 'resume' ? 'reverify' : status?.activation ? 'replace' : 'activate'
        const id = await runCheck(api, { signal: t.signal, purpose, onProgress: say })
        sending = what === 'resume' ? { challenge_id: id } : activationArgs(id, purpose)
      }
      const ready = await previewChecked(api, goal, sending, { signal: t.signal })
      if (!t.signal.aborted) setResume({ phase: 'ready', step: goal, args: sending, preview: ready,
        text: what === 'resume' ? 'Both key checks are done. The ledger is ready to resume.'
          : what === 'new-key' ? 'Both key checks are done. The new key can be turned on.'
          : what === 'accept' ? [ready.values.statement, ready.values.rollback].filter(Boolean).join(' ') : 'Ending this key stops all sending until a new key is on.' })
    } catch (cause) {
      if (!t.signal.aborted) { setResume(null); setNotice(problem(cause, what === 'resume' ? 'The ledger was not resumed.' : 'Nothing was recorded.')) }
    } finally {
      if (resumeTask.current === t) resumeTask.current = null
      void refresh()
    }
  }

  async function sendGuided() {
    if (busy || resumeTask.current || resume?.phase !== 'ready' || !resume.args || !resume.preview) return
    const { step: goal, args: sending, preview: shown } = resume
    const t = resumeTask.current = new AbortController()
    setNotice('')
    setResume({ phase: 'sending', step: goal, text: goal === 'resume' ? 'Resuming…' : 'Recording…' })
    try {
      const r = await confirmChecked(api, goal, sending, shown, { signal: t.signal,
        onProgress: text => { if (!t.signal.aborted && text) setResume({ phase: 'sending', step: goal, text }) } })
      if (t.signal.aborted) return
      setResume(null)
      setNotice(r.state === 'committed' ? DONE[goal] ?? 'Recorded.'
        : 'The step was sent but is not confirmed yet. Refresh the status before doing anything else.')
    } catch (cause) {
      if (!t.signal.aborted) { setResume(null); setNotice(problem(cause, 'The step was not confirmed. Refresh the status before doing anything else.')) }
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
  const next = nextStep(status)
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
      {a && <div className="ledger-resume" aria-label="Next step">
        <h3>{NEXT[next].title}</h3>
        <p className="muted">{NEXT[next].text}</p>
        {next === 'new-key' && status.policy && <ol>
          <li>In Fal, make a new API key for this team: Custom permissions, only {status.policy.permissions.join(', ')}, ending within {status.policy.maxLifetimeDays} days.</li>
          <li>Limit it to these models: {status.policy.endpoints.join(', ')}. Limit it to this address: {status.policy.egressIps.join(', ')}.
            Studio cannot check these two limits, so set them with care.</li>
          <li>Paste the key into the Azure Key Vault page, never here.</li>
          <li>Come back here and select <strong>Turn on the new key</strong>.</li>
        </ol>}
        {resume && <p role="status">{resume.text}</p>}
        {!resume && next !== 'none' && next !== 'open' && next !== 'baseline' && next !== 'stop' &&
          <button type="button" className="primary" disabled={busy} onClick={() => void startGuided(next)}>{NEXT[next].button}</button>}
        {!resume && next === 'stop' && <button type="button" className="primary" disabled={busy} onClick={() => void stop()}>Stop the ledger</button>}
        {resume?.phase === 'ready' && <>
          <details><summary>What you will confirm</summary><pre>{JSON.stringify(resume.preview?.values, null, 2)}</pre></details>
          <button type="button" className="primary" disabled={busy} onClick={() => void sendGuided()}>{CONFIRM[resume.step]}</button>
          <button type="button" className="secondary" onClick={() => setResume(null)}>Not now</button>
        </>}
      </div>}
      {status && status.policy && <div className="ledger-facts" aria-label="The render key">
        <h3>The render key</h3>
        <p><strong>Checked by the system:</strong> it belongs to this team, it is the key in the vault, it can only submit renders, and it ends within {status.policy.maxLifetimeDays} days.</p>
        <p><strong>Not checked, because Fal does not report it:</strong> which models and addresses the key is limited to. {status.policy.acceptedAt
          ? `You accepted this on ${new Date(status.policy.acceptedAt).toLocaleDateString()}.` : 'You have not accepted this yet.'}</p>
      </div>}
      <details className="ledger-all-steps" open={!!a && next === 'baseline' || undefined}><summary>All setup steps</summary>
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
      <div>
        <button type="button" className="primary" disabled={busy} onClick={() => void preview()}>{busy && (step === 'record-activation' || step === 'resume') ? 'Checking…' : 'Preview this step'}</button>
      </div>
      {pending && pending.step === step && <div className="ledger-preview" aria-label="Step preview">
        <h3>What you will confirm</h3>
        <pre>{JSON.stringify(pending.preview.values, null, 2)}</pre>
        <p className="muted">Confirmation {pending.preview.confirm.slice(0, 16)}…</p>
        <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>Confirm with owner sign-in</button>
      </div>}
      </details>
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}
