import { useContext, useEffect, useState } from 'react'
import { placeOf, type Build } from './longVideoBuild.mjs'
import { MONEY_WORDS, moneyText, type Amounts, type MoneyApart } from './moneyApart.mjs'
import { MoneyReading } from './moneyReading'
import './LongVideoShotMoney.css'

// R188, R168.08: the three kinds of money in the same row of each shot. Display only; read again with the build's status.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const Three = ({ of }: { of: Amounts }) => <><td data-label="Held: ">{usd(of.heldCents)}</td><td data-label="Booked: ">{usd(of.bookedCents)}</td><td data-label="Billed by Fal: ">{usd(of.billedCents)}</td></>

export function LongVideoShotMoney({ build, lastRead }: { build: Build; lastRead: number | null }) {
  const read = useContext(MoneyReading)
  const [money, setMoney] = useState<MoneyApart | null>(null)
  const [failed, setFailed] = useState(false)
  const id = build.maxCents === null ? null : build.id
  useEffect(() => {
    if (!read || !id) return
    const reading = new AbortController()
    read(id, reading.signal).then(got => { if (!reading.signal.aborted) { setMoney(got); setFailed(false) } },
      () => { if (!reading.signal.aborted) setFailed(true) })
    return () => reading.abort()
  }, [read, id, lastRead])
  if (!read || !id) return null
  const shown = money?.id === id ? money : null
  if (!shown) return failed ? <p role="status">The amounts of each shot are not available right now. They refresh by themselves.</p> : null
  return <section className="shot-money" aria-labelledby="shot-money-heading">
    <h4 id="shot-money-heading">This video’s money, shot by shot</h4>
    <p>Approved maximum {usd(shown.maxCents)}. {moneyText(shown)}</p>
    {failed && <p role="status">This could not be read again just now. It shows the amounts of {new Date(shown.asOf).toLocaleTimeString()}.</p>}
    <table><thead><tr><th scope="col">Shot</th><th scope="col">Held</th><th scope="col">Booked</th><th scope="col">Billed by Fal</th><th scope="col">State</th></tr></thead>
      <tbody>{shown.shots.map(s => <tr key={s.position}><th scope="row">Shot {placeOf(build.film, s.position)}</th><Three of={s} /><td>{MONEY_WORDS[s.state]}</td></tr>)}</tbody>
      <tfoot><tr><th scope="row">Together</th><Three of={shown} /><td /></tr></tfoot></table>
    <p className="muted">Held money is set aside, not spent. Booked is what our ledger counts as spent: a finished shot counts with its approved maximum, also when Fal billed less.
      Billed is what Fal’s records say. It is part of the booked amount, not added to it.</p>
  </section>
}
