import { dayTime } from './filmVersions.mjs'
import type { Waiting } from './useWaiting'

export function StudioWaiting({ waiting, stay = false }: { waiting: Waiting | null; stay?: boolean }) {
  if (!waiting) return null
  return <div className="studio-waiting" role="status">
    <strong>{waiting.what}</strong>
    <span>Started {dayTime(new Date(waiting.since).toISOString())}. It usually takes 1 to 10 minutes: Azure looks for new work every 5 minutes.</span>
    {waiting.ahead !== null && waiting.ahead > 0 && <span>{waiting.ahead === 1 ? 'One request is' : `${waiting.ahead} requests are`} before yours.</span>}
    <span>{stay ? 'Keep this page open until it is done.' : 'You do not have to press anything. A reload of this page does not stop it.'}</span>
  </div>
}
