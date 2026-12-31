import { useCallback, useRef, useState } from 'react'
import { ahead } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'

export type Waiting = { what: string; since: number; ahead: number | null }
/** What the page says while the voice job has a request: what it is, since when, and how many stand before it. */
export function useWaiting(films: FilmsApi) {
  const [waiting, setWaiting] = useState<Waiting | null>(null)
  const id = useRef('')
  const begin = useCallback((what: string, since = Date.now()) => { id.current = ''; setWaiting({ what, since, ahead: null }) }, [])
  const end = useCallback(() => setWaiting(null), [])
  /** Options for smallTask and finished: the line is looked at now and then, and never decides anything. */
  const follow = useCallback((signal: AbortSignal, task = '') => {
    id.current = task
    return {
      signal, sent: (v: string) => { id.current = v },
      waits: (n: number) => {
        if (n % 8 || !id.current) return
        void films.list(signal).then(got => {
          const before = ahead(got.versions, id.current)
          if (!signal.aborted) setWaiting(now => now && now.ahead !== before ? { ...now, ahead: before } : now)
        }, () => {})
      },
    }
  }, [films])
  return { waiting, begin, end, follow }
}

