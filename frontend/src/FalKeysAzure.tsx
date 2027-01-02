import { useState } from 'react'
import { KEYS, WORDS, askAzure, azureRecord } from './falKeys.mjs'
import type { AzureRun, FalKeysApi, FalKeysStatus } from './falKeys.mjs'

// R211: two things that only ADMIN can confirm, because only he can look in Azure: the install's receipt, once, and the end of a run
// that died without a word. Two clicks each: the first lets the ledger judge, the second opens the sign-in at once.

type Props = { api: FalKeysApi; signIn: () => Promise<string>; status: FalKeysStatus; working: boolean; say: (text: string) => void; changed: () => void }
type Asked = { kind: 'run'; record: AzureRun; confirm: string; status: string; endedAt: string } | { kind: 'receipt'; receipt: string; confirm: string }
const at = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const said = (cause: unknown, otherwise: string) => {
  const code = (cause as { code?: unknown })?.code
  return typeof code === 'string' && Object.hasOwn(WORDS, code) ? WORDS[code] : otherwise
}

export default function FalKeysAzure({ api, signIn, status, working, say, changed }: Props) {
  const [receipt, setReceipt] = useState('')
  const [answer, setAnswer] = useState('')
  const [asked, setAsked] = useState<Asked | null>(null)
  const [busy, setBusy] = useState(false)
  const held = [...new Map(status.keys.flatMap(k => k.heldBy.map(h => [h.execution, { ...h, purpose: k.purpose }] as const))).values()]
  const off = working || busy

  async function look(kind: 'run' | 'receipt') {
    say('')
    const record = kind === 'run' ? azureRecord(answer) : null, print = receipt.trim().toLowerCase()
    if (kind === 'run' && !record) return say(WORDS.key_run_record)
    if (kind === 'receipt' && !/^[0-9a-f]{64}$/.test(print)) return say('The receipt’s SHA-256 has 64 characters, 0 to 9 and a to f. Copy it again.')
    setBusy(true)
    try {
      if (record) setAsked({ kind: 'run', record, ...(await api.runPreview(record)) })
      else setAsked({ kind: 'receipt', receipt: print, confirm: await api.handoverPreview(print) })
    } catch (cause) { say(said(cause, 'That could not be checked. Nothing was changed.')) } finally { setBusy(false) }
  }

  async function confirm() {
    if (!asked) return
    const opened = signIn()                                         // straight from the click: the sign-in window
    setBusy(true)
    try {
      if (asked.kind === 'run') { await api.endRun(asked.record, asked.confirm, await opened); setAnswer(''); say('That run is over. The old key is switched off by itself, usually within five minutes.') }
      else { await api.handover(asked.receipt, asked.confirm, await opened); setReceipt(''); say('The set-up is finished. Keys can be replaced now.') }
    } catch (cause) { say(said(cause, 'That was not confirmed. Look at this page again before you try once more.')) } finally { setAsked(null); setBusy(false); changed() }
  }

  const buttons = (text: string) => <div className="studio-actions"><button type="button" className="primary" disabled={off} onClick={() => void confirm()}>{text}</button>
    <button type="button" className="secondary" disabled={off} onClick={() => setAsked(null)}>Cancel</button></div>
  return <>
    {status.handedOver === false && <section className="studio-card" aria-labelledby="fal-keys-receipt"><h2 id="fal-keys-receipt">Last step of the set-up</h2>
      <p>Every job has shown its key. Before a key can be replaced, confirm the receipt of the install’s second part for the keys. It shows that every older run of the jobs had ended.</p>
      {asked?.kind === 'receipt' ? <><p>Receipt <code>{asked.receipt.slice(0, 12)}…</code>, with the result PASS. You sign in again first.</p>{buttons('Sign in and confirm the receipt')}</>
        : <form onSubmit={e => { e.preventDefault(); void look('receipt') }}><div className="studio-fields"><label>The receipt’s SHA-256<input value={receipt} autoComplete="off" spellCheck={false} disabled={off} onChange={e => setReceipt(e.target.value)} /></label></div>
          <button type="submit" className="primary" disabled={off || !receipt}>Go on</button></form>}</section>}
    {held.length > 0 && <section className="studio-card" aria-labelledby="fal-keys-held"><h2 id="fal-keys-held">An old key waits for a run to end</h2>
      <p>{held.length === 1 ? 'One run' : `${held.length} runs`} loaded an old key and {held.length === 1 ? 'has' : 'have'} not said that {held.length === 1 ? 'it is' : 'they are'} over. Until then the old key stays on. The new key works normally. A run that is still at work ends by itself; look here again after an hour.</p>
      <p>If a run stays here, it has probably broken off. Ask Azure about it: open the Cloud Shell in the Azure portal, paste the line, and copy the whole answer into the field below.</p>
      {held.map(h => <div key={h.execution}><h3>{h.execution}</h3><p className="muted">{KEYS[h.purpose].name}, loaded {at(h.since)}</p><pre className="fal-keys-line"><code>{askAzure(h)}</code></pre></div>)}
      {asked?.kind === 'run' ? <><p>Azure says that <strong>{asked.record.name}</strong> ended {at(asked.endedAt)}, with the state {asked.status}. This is kept for good. You sign in again first.</p>{buttons('I have looked in Azure. This run is over')}</>
        : <form onSubmit={e => { e.preventDefault(); void look('run') }}><div className="studio-fields"><label>Azure’s answer<textarea rows={7} value={answer} spellCheck={false} disabled={off} onChange={e => setAnswer(e.target.value)} /></label></div>
          <button type="submit" className="primary" disabled={off || !answer}>Check Azure’s answer</button></form>}</section>}
  </>
}
