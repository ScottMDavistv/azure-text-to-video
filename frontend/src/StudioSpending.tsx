import { useEffect, useState } from 'react'
import { readSpendingSnapshot, type SpendingBinding, type SpendingRead } from './studioSpending.mjs'

type Source = { snapshot: unknown; binding: SpendingBinding }
function SpendingValue({ value }: { value: SpendingRead }) {
  if (value.state === 'unavailable') return <p>Unavailable</p>
  return <div>
    <p><strong>{value.amount}</strong>{value.state === 'stale' ? ' · Last known (stale)' : ''}</p>
    <p>{value.scopeLabel}{value.periodStart ? ' · Since ' + value.periodStart + ' UTC' : ''}</p>
    <p>Last checked <time dateTime={value.checkedAt}>{new Date(value.checkedAt).toLocaleString()}</time></p>
  </div>
}

export function StudioSpending({ fal, azure }: { fal?: Source; azure?: Source }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!fal && !azure) return
    const tick = () => setNow(Date.now())
    const frame = window.requestAnimationFrame(tick)
    const timer = window.setInterval(tick, 30_000)
    window.addEventListener('focus', tick)
    return () => {
      window.cancelAnimationFrame(frame)
      window.clearInterval(timer)
      window.removeEventListener('focus', tick)
    }
  }, [fal, azure])
  return <section className="long-video-preview" aria-labelledby="lv-spending-heading">
    <h3 id="lv-spending-heading">Billing summary</h3>
    <div className="stats">
      <section className="stat" aria-label="Fal credit remaining">
        <h4>Fal credit remaining</h4>
        <SpendingValue value={readSpendingSnapshot(fal?.snapshot, fal?.binding.kind === 'fal-credit' ? fal.binding : undefined, now)} />
      </section>
      <section className="stat" aria-label="Azure spend this month">
        <h4>Azure spend this month</h4>
        <SpendingValue value={readSpendingSnapshot(azure?.snapshot, azure?.binding.kind === 'azure-month-to-date' ? azure.binding : undefined, now)} />
      </section>
    </div>
    <p className="muted">Figures are separate from the render estimate and project budget. Usage can post late. Azure spend is not a final invoice.</p>
  </section>
}
