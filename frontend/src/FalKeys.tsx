import { useCallback, useEffect, useRef, useState } from 'react'
import { KEYS, PURPOSES, WORDS, activate, createPaste, mayTryAgain, stateWords, waitForCheck } from './falKeys.mjs'
import type { FalKey, FalKeysApi, FalKeysStatus, KeyPurpose, KeysStart, Paste } from './falKeys.mjs'
import { checkDone, confirmChecked, previewChecked, runCheck } from './ledgerResume.mjs'
import FalKeysAzure from './FalKeysAzure'
import './StudioPages.css'
import './FalKeys.css'

// R205 to R212, R244: the four Fal keys. ADMIN pastes a new one; Fal's own list decides whether it is right; a new sign-in
// saves it. The pasted text lives in the input and in one object in memory, and is wiped on every way out of this page.

type Setup = { status: (signal: AbortSignal) => Promise<unknown>; preview: unknown; run: unknown; stop: (signal: AbortSignal) => Promise<'stopped' | 'stop_pending_confirmation'> }
type Props = { api: FalKeysApi; setup: Setup; signIn: () => Promise<string>; onClose: () => void; openSetup: () => void }
type Step = { at: 'idle' | 'checking' | 'ready' | 'saving' | 'activating'; purpose: KeyPurpose; text: string; until?: string; rights?: string[]; itself?: boolean }

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { dateStyle: 'medium' })
const at = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const said = (cause: unknown, otherwise: string) => {
  const code = (cause as { code?: unknown })?.code
  return typeof code === 'string' && Object.hasOwn(WORDS, code) ? WORDS[code] : otherwise
}
const IDLE: Step = { at: 'idle', purpose: 'render', text: '' }

export default function FalKeys({ api, setup, signIn, onClose, openSetup }: Props) {
  const [status, setStatus] = useState<FalKeysStatus | null>(null)
  const [failed, setFailed] = useState(false)
  const [purpose, setPurpose] = useState<KeyPurpose>('render')
  const [step, setStep] = useState<Step>(IDLE)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [first, setFirst] = useState<KeysStart | null>(null)
  const [endsOn, setEndsOn] = useState('')
  const [end, setEnd] = useState<{ key: FalKey | null; version: string | null; confirm: string } | null>(null)
  const input = useRef<HTMLInputElement | null>(null)
  const paste = useRef<Paste | null>(null)
  const task = useRef<AbortController | null>(null)

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const got = await api.status(signal)
      if (!signal?.aborted) { setStatus(got); setFailed(false) }
    } catch { if (!signal?.aborted) setFailed(true) }
  }, [api])
  useEffect(() => {
    const reading = new AbortController()
    const first = setTimeout(() => void refresh(reading.signal), 0)
    const again = setInterval(() => void refresh(reading.signal), 20_000)
    return () => { clearTimeout(first); clearInterval(again); reading.abort() }
  }, [refresh])
  useEffect(() => {
    const wipe = () => { paste.current?.forget(); if (input.current) input.current.value = '' }
    window.addEventListener('pagehide', wipe)
    return () => { window.removeEventListener('pagehide', wipe); wipe(); task.current?.abort() }
  }, [])

  const begin = () => { task.current?.abort(); task.current = new AbortController(); setNotice(''); return task.current.signal }
  const working = step.at === 'checking' || step.at === 'saving' || step.at === 'activating' || busy !== null
  const cancel = () => { task.current?.abort(); paste.current?.forget(); setStep(IDLE) }

  async function check() {
    const text = input.current?.value ?? ''
    if (input.current) input.current.value = ''                    // out of the page at once; only ``paste`` holds it now
    const signal = begin()
    if (alone && !endsOn) { setNotice('Give the end date that Fal shows for the new key, then paste the key again.'); return }
    const mine = paste.current = createPaste({ api, signIn })
    setStep({ at: 'checking', purpose, text: alone ? 'Reading…' : 'Looking the key up in Fal’s own list. This usually takes up to five minutes. You can leave this page open.' })
    try {
      const got = await mine.check(purpose, text, { signal, ...(alone ? { endsOn } : {}) })
      if (signal.aborted) return
      if (!got.ok) { setStep(IDLE); setNotice(got.text); return }
      setStep({ at: 'ready', purpose, text: '', until: got.result.expiresAt ?? undefined, rights: got.result.permissions ?? [], itself: got.result.itself })
    } catch (cause) {
      if (!signal.aborted) { setStep(IDLE); setNotice(said(cause, 'The key could not be checked. Nothing was saved.')) }
    }
  }

  async function turnOn(old = false) {
    const signal = task.current && !task.current.signal.aborted ? task.current.signal : begin()
    const say = (text: string | null) => { if (!signal.aborted && text) setStep({ at: 'activating', purpose: 'render', text }) }
    say(old ? 'Turning the old key on again. This takes up to ten minutes. You can press the button again if you close the page.' : 'Saved. Turning the new key on. This takes up to ten minutes; if you close the page, press Continue later.')
    try {
      await activate(setup, { signal, onProgress: say, runCheck, checkDone, previewChecked, confirmChecked })
      if (!signal.aborted) setNotice(`The ${old ? 'old' : 'new'} render key is on. The ledger is still stopped. Press Resume in the ledger setup when you want to render.`)
    } catch (cause) {
      if (!signal.aborted) setNotice(said(cause, (cause instanceof Error && !('status' in cause) ? cause.message : old ? 'The old key is not on yet.' : 'The new key is saved, but it is not on yet.') + (old ? ' You can try again.' : ' Press Continue to go on; there is nothing to paste again.')))
    } finally { if (!signal.aborted) { setStep(IDLE); void refresh() } }
  }

  async function save() {
    const mine = paste.current
    if (!mine || step.at !== 'ready') return
    const ready = step
    const signal = begin()
    const opened = mine.save({ signal })                            // first of all, straight from the click: the sign-in window
    setStep({ ...ready, at: 'saving', text: 'Sign in again in the Microsoft window, with your second factor.' })
    try {
      const done = await opened
      if (signal.aborted) return
      if (done === 'unclear') { setStep(IDLE); setNotice(WORDS.key_outcome_unknown) }
      else if (ready.purpose === 'render') await turnOn()
      else { setStep(IDLE); setNotice(`The new ${KEYS[ready.purpose].name.toLowerCase()} is saved. ${ready.purpose === 'clip' ? 'It is taken into use after the first shot it saves.' : ready.itself ? 'Its first run now checks it with Fal’s own list, in about five minutes. Only then is it taken into use. Look at the list below.' : 'It is taken into use after its first good run, in about five minutes.'}${ready.itself ? '' : ' Until then the present one works on.'}`) }
    } catch (cause) {
      if (signal.aborted) return
      const again = mine.held()
      setStep(again ? ready : IDLE)
      setNotice(said(cause, again ? 'The sign-in was not finished. Nothing was saved. You can try again.' : 'The key was not saved.'))
      if (!again && mayTryAgain((cause as { code?: unknown })?.code)) setNotice('The key was not saved. Paste it again.')
    } finally { void refresh() }
  }

  async function checkNow(k: FalKey) {
    const signal = begin()
    setBusy(k.purpose)
    setNotice(`Checking the ${KEYS[k.purpose].name.toLowerCase()} in Fal’s own list. This usually takes up to five minutes. Nothing is changed.`)
    try {
      const got = await waitForCheck(api, await api.check(k.purpose, null, signal), { signal })
      if (!signal.aborted) setNotice(got.state === 'passed' ? `The ${KEYS[k.purpose].name.toLowerCase()} is right: Fal lists it in the app’s account, with exactly the approved rights.`
        : got.state === 'refused' ? WORDS[got.reason ?? ''] ?? 'Fal’s answer does not fit this key.' : 'Fal’s list was not read in time. Try again later.')
    } catch (cause) { if (!signal.aborted) setNotice(said(cause, 'The key could not be checked.')) } finally { setBusy(null); void refresh() }
  }

  // Two clicks: the first reads what is confirmed, so that the second can open the sign-in window at once.
  async function askEnd(k: FalKey | null) {
    const signal = begin()
    const version = k?.candidateVersion ?? null
    setBusy('end')
    try {
      const confirm = k && version ? await api.discardPreview(k.purpose, version, signal) : await api.unclearPreview(signal)
      if (!signal.aborted) setEnd({ key: k, version, confirm })
    } catch (cause) { if (!signal.aborted) setNotice(said(cause, 'That is not possible now. Nothing was changed.')) } finally { setBusy(null) }
  }

  async function endIt() {
    if (!end) return
    const signal = begin()
    const opened = signIn()                                         // straight from the click: the sign-in window
    setBusy('end')
    try {
      if (end.key && end.version) {
        await api.discard(end.key.purpose, end.version, end.confirm, await opened, signal)
        setNotice('The new key was discarded and will not be used. It is not switched off yet: the list below says when it is. End it in Fal as well.')
      } else {
        await api.endUnclear(end.confirm, await opened, signal)
        setNotice('The unclear save is ended. End that key in Fal, and make a new one if you still want to replace it.')
      }
    } catch (cause) { if (!signal.aborted) setNotice(said(cause, 'That was not confirmed. Look at the list below before you try again.')) } finally { setEnd(null); setBusy(null); void refresh() }
  }

  async function showFirst() {
    const signal = begin()
    setBusy('first')
    try { setFirst(await api.startPreview(signal)) }
    catch (cause) { if (!signal.aborted) setNotice(said(cause, 'The keys in use could not be read. Nothing was changed.')) } finally { setBusy(null) }
  }

  async function start() {
    if (!first) return
    const signal = begin()
    const opened = signIn()                                         // straight from the click: the sign-in window
    setBusy('first')
    try {
      await api.start(first.confirm, await opened, signal)
      setNotice('The Fal keys page is set up. No key was changed.')
    } catch (cause) { if (!signal.aborted) setNotice(said(cause, 'The page was not set up. No key was changed. You can try again.')) } finally { setFirst(null); setBusy(null); void refresh() }
  }

  async function stop() {
    setBusy('stop')
    try { setNotice(await setup.stop(begin()) === 'stopped' ? 'The ledger is stopped.' : 'The stop was sent. It is not confirmed yet.') }
    catch { setNotice('The stop was not confirmed. Try again.') } finally { setBusy(null); void refresh() }
  }

  const keys = new Map(status?.keys.map(k => [k.purpose, k]))
  const chosen = keys.get(purpose)
  const alone = purpose === 'billing' && chosen?.checksItself === true      // no key is left that could look this one up
  const blocked = !!status && (status.handedOver === false || status.idle !== true || status.unclear !== null || !!chosen?.candidateVersion || chosen?.state === 'proving' || chosen?.oldStillOn === true)
  return <div className="studio-pages fal-keys">
    <header className="studio-head"><h1>Fal keys</h1><p className="muted">Four keys, each for one purpose. A key is never shown here.</p></header>
    <div className="studio-actions"><button type="button" className="secondary" onClick={onClose}>Back</button>
      <button type="button" className="secondary" onClick={openSetup}>Ledger setup</button></div>
    <p role="status" aria-live="polite">{notice}</p>
    {!status && <section className="studio-card"><p>{failed ? 'The keys could not be read yet. The video server may still be starting. Studio tries again by itself.' : 'Reading…'}</p></section>}
    {status && !status.started && <section className="studio-card" aria-labelledby="fal-keys-first"><h2 id="fal-keys-first">Set up this page, once</h2>
      <p>Studio first writes down which four keys are in use today. This changes no key.</p>
      {first && <dl className="studio-facts">{first.keys.map(k => <div key={k.purpose}><dt>{KEYS[k.purpose].name}</dt><dd>Ends {day(k.expiresAt)}</dd></div>)}</dl>}
      <div className="studio-actions">{first ? <button type="button" className="primary" disabled={working} onClick={() => void start()}>Sign in and confirm</button>
        : <button type="button" className="primary" disabled={working} onClick={() => void showFirst()}>Show the keys in use</button>}</div></section>}
    {status?.started && <>
      {status.unclear && <section className="studio-card" aria-labelledby="fal-keys-unclear"><h2 id="fal-keys-unclear">One save is unclear</h2>
        <p>The answer to saving the {KEYS[status.unclear.purpose].name.toLowerCase()} at {at(status.unclear.since)} was lost. {status.unclear.looks === 0 ? 'Studio starts to look for it after ten minutes.' : `Studio has looked for it ${status.unclear.looks === 1 ? 'once' : `${status.unclear.looks} times`} and has not found it. That does not prove that it was not saved.`} Until this is settled, no other key can be saved and Resume is off.</p>
        {status.unclear.mayEnd ? <><p>You can end it after you have looked in Azure that this key has no new version, or have switched that version off there.</p>
          <div className="studio-actions"><button type="button" className="secondary" disabled={working} onClick={() => void askEnd(null)}>I have looked in Azure. End it</button></div></> : <p className="muted">Studio goes on looking by itself.</p>}</section>}
      {end && <section className="studio-card" aria-labelledby="fal-keys-end"><h2 id="fal-keys-end">{end.key ? `Discard the new ${KEYS[end.key.purpose].name.toLowerCase()}?` : 'End the unclear save?'}</h2>
        <p>{end.key ? 'The present key stays as it is. You sign in again first.' : 'This makes no key the one in use and writes nothing to the vault. You sign in again first.'}</p>
        <div className="studio-actions"><button type="button" className="primary" disabled={working} onClick={() => void endIt()}>{end.key ? 'Sign in and discard' : 'Sign in and end it'}</button>
          <button type="button" className="secondary" disabled={working} onClick={() => setEnd(null)}>Cancel</button></div></section>}
      <section className="studio-card" aria-labelledby="fal-keys-now"><h2 id="fal-keys-now">The keys today</h2>
        <div className="studio-scroll"><table className="studio-list"><thead><tr><th scope="col">Key</th><th scope="col">State</th><th scope="col">Ends in Fal</th><th scope="col">Last change</th><th scope="col"><span className="studio-hidden">Actions</span></th></tr></thead>
          <tbody>{PURPOSES.map(p => keys.get(p)).filter((k): k is FalKey => !!k).map(k => <tr key={k.purpose}>
            <th scope="row"><strong>{KEYS[k.purpose].name}</strong><span className="muted">{KEYS[k.purpose].about}</span></th>
            <td className="fal-keys-state">{stateWords(k)}{k.purpose === 'render' && k.program && !k.program.rulesInForce && <span className="muted">The approved rules have changed since it was turned on.</span>}</td>
            <td data-label="Ends in Fal: ">{day(k.expiresAt)}<span className="muted">{k.warn ? <strong>{k.daysLeft === 0 ? 'Ends today or has ended' : `${k.daysLeft} days left. Replace it now.`}</strong> : `${k.daysLeft} days left`}{day(k.usableUntil) !== day(k.expiresAt) && <> Usable here until {day(k.usableUntil)}.</>}</span></td>
            <td data-label="Last change: ">{k.replacedAt ? <>{at(k.replacedAt)}<span className="muted">by {k.savedBy}</span></> : 'Before this page'}{k.checkedAt && <span className="muted">Checked in Fal’s list {at(k.checkedAt)}</span>}{k.seenAt && <span className="muted">Seen at work {at(k.seenAt)}</span>}</td>
            <td><span className="studio-actions">
              {k.state === 'waiting_for_activation' && <button type="button" className="primary" disabled={working} onClick={() => { begin(); void turnOn() }}>Continue</button>}
              {k.state === 'can_return' && <button type="button" className="primary" disabled={working || status.idle !== true} onClick={() => { begin(); void turnOn(true) }}>Turn it on again</button>}
              {k.candidateVersion && <button type="button" className="secondary" disabled={working || status.idle !== true} aria-label={`Discard the new ${KEYS[k.purpose].name.toLowerCase()}`} onClick={() => void askEnd(k)}>Discard the new one</button>}
              <button type="button" className="secondary" disabled={working} aria-label={`Check the ${KEYS[k.purpose].name.toLowerCase()} now`} onClick={() => void checkNow(k)}>{busy === k.purpose ? 'Checking…' : 'Check now'}</button></span></td>
          </tr>)}</tbody></table></div>
        {status.keys.filter(k => k.refusedWhy).map(k => <p key={k.purpose}><strong>The last new {KEYS[k.purpose].name.toLowerCase()} was not taken into use.</strong> {WORDS[k.refusedWhy!] ?? 'Fal’s answer does not fit it.'} End it in Fal and make a new one.</p>)}
        {status.keys.filter(k => k.oldStillOn).map(k => <p key={k.purpose}>A {KEYS[k.purpose].name.toLowerCase()} that is no longer used is <strong>not switched off yet.</strong> {k.heldBy.length ? 'It waits for a run that has not said that it is over; see below.' : 'That happens by itself while the ledger is stopped and no video is being built.'}</p>)}
        {status.keys.filter(k => k.endOldInFalSince).map(k => <p key={k.purpose}>The old or discarded {KEYS[k.purpose].name.toLowerCase()} is off here since {at(k.endOldInFalSince!)}. <strong>End it in Fal too,</strong> if you have not done so. Studio cannot do that.</p>)}
      </section>
      <FalKeysAzure api={api} signIn={signIn} status={status} working={working || step.at !== 'idle'} say={setNotice} changed={() => void refresh()} />
      <section className="studio-card" aria-labelledby="fal-keys-new"><h2 id="fal-keys-new">Replace a key</h2>
        {status.idle !== true && <p>A key can be replaced only while the ledger is stopped and no video is being built. {status.sendingStopped !== true && <button type="button" className="secondary" disabled={busy !== null} onClick={() => void stop()}>Stop the ledger</button>}</p>}
        <form onSubmit={e => { e.preventDefault(); void check() }} autoComplete="off">
          {alone && <p>The billing key in use has ended, or Fal refuses it. It is the key that looks up new ones, so <strong>a new billing key has to check itself.</strong> It is saved first. Its first run then asks Fal whose key it is, what it may do and when it ends, before Studio reads anything else with it. Give the end date that Fal shows.</p>}
          <div className="studio-fields">
            <label>Which key<select value={purpose} disabled={step.at !== 'idle' || working} onChange={e => { setPurpose(e.target.value as KeyPurpose); setNotice('') }}>{PURPOSES.map(p => <option key={p} value={p}>{KEYS[p].name}</option>)}</select></label>
            <label>New key from Fal<input ref={input} type="password" name="new-fal-key" autoComplete="off" autoCapitalize="off" spellCheck={false} disabled={step.at !== 'idle' || working || blocked} /></label>
            {alone && <label>Ends in Fal on<input type="date" value={endsOn} disabled={step.at !== 'idle' || working || blocked} onChange={e => setEndsOn(e.target.value)} /></label>}
          </div>
          {step.at === 'idle' && <button type="submit" className="primary" disabled={working || blocked}>Check the key</button>}
        </form>
        {status.idle === true && status.handedOver !== false && blocked && <p className="muted">The last change is not finished yet.</p>}
        {step.at !== 'idle' && step.text && <p role="status">{step.text}</p>}
        {step.at === 'ready' && <div><h3>{step.itself ? 'This key is not checked yet' : 'This key is right'}</h3>
          <dl className="studio-facts"><div><dt>For</dt><dd>{KEYS[step.purpose].name}</dd></div>{step.itself ? <div><dt>Account, rights and end date</dt><dd>Checked with Fal in its first run</dd></div> : <><div><dt>In the app’s Fal account</dt><dd>Yes</dd></div>
            <div><dt>Rights</dt><dd>{step.rights?.join(', ')}</dd></div>{step.until && <div><dt>Ends</dt><dd>{at(step.until)}</dd></div>}</>}</dl>
          {KEYS[step.purpose].model && <p className="muted">Fal does not tell Studio which models and addresses the key allows. Please check those in Fal yourself.</p>}
          <p>{step.purpose === 'render' ? 'The present render key stops working as soon as the new one is saved. The ledger stays stopped.' : step.itself ? 'If anything is not as approved, the key is discarded and never used. Resume stays off until it has passed.' : 'The present key works on until the new one has proven itself.'} You sign in again first.</p></div>}
        {step.at !== 'idle' && <div className="studio-actions">
          {step.at === 'ready' && <button type="button" className="primary" onClick={() => void save()}>{step.purpose === 'render' ? 'Save and activate' : 'Save'}</button>}
          {(step.at === 'ready' || step.at === 'checking') && <button type="button" className="secondary" onClick={cancel}>Cancel</button>}</div>}
      </section>
    </>}
  </div>
}
