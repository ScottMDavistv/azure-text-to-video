import { useEffect, useState } from 'react'
import './StudioStart.css'

const SLOW_MS = 8000

/** 5.4.2: what Studio shows before a project is open. It starts nothing and has no form. */
export default function StudioStart({ signedIn, projects, failed, ask = false, waking = false, retry, open }: {
  signedIn: boolean
  projects: { id: string; name: string }[] | null
  failed: boolean
  ask?: boolean                     // 5.5 (R161): not a failure; Microsoft wants one more press
  waking?: boolean
  retry: () => void
  open: (id: string) => void
}) {
  const waiting = signedIn && !failed && projects === null
  return (
    <section className="studio-start panel" aria-labelledby="studio-start-title" aria-busy={waiting}>
      {!signedIn ? <>
        <h1 id="studio-start-title">Sign in to open Studio</h1>
        <p>Select <strong>Sign in with Microsoft</strong> at the top of the page.</p>
      </> : failed && ask ? <>
        <h1 id="studio-start-title">One more step</h1>
        <p role="status">Microsoft asks you to confirm that Studio may read your projects. This is needed once.</p>
        <button type="button" className="primary" onClick={retry}>Continue</button>
      </> : failed ? <>
        <h1 id="studio-start-title">Your projects could not be loaded</h1>
        <p role="alert">Nothing was changed. Your videos are not affected.</p>
        <button type="button" className="primary" onClick={retry}>Try again</button>
      </> : projects === null ? <Opening waking={waking} /> : !projects.length ? <>
        <h1 id="studio-start-title">No project for this account</h1>
        <p>Sign in with another account, or ask the owner of the project for access.</p>
      </> : <>
        <h1 id="studio-start-title">Choose a project</h1>
        <ul>{projects.map(project => <li key={project.id}>
          <button type="button" className="secondary" onClick={() => open(project.id)}>{project.name}</button></li>)}</ul>
      </>}
    </section>
  )
}

function Opening({ waking }: { waking: boolean }) {
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), SLOW_MS)
    return () => window.clearTimeout(timer)
  }, [])
  return <>
    <h1 id="studio-start-title">{waking || slow ? 'Waking up…' : 'Opening your project…'}</h1>
    <p role="status">{waking || slow ? 'Studio was asleep and is starting. This usually takes about a minute. The page goes on by itself.' : 'One moment.'}</p>
  </>
}
