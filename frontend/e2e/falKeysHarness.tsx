// R205, test only: the real Fal keys page and Studio's real request layer, over the local server of fal-keys.browser.py.
import { createRoot } from 'react-dom/client'
import FalKeys from '../src/FalKeys'
import { createVideoApi } from '../src/secureJourney.mjs'
import '../src/index.css'
import '../src/App.css'

const project = '00000000-0000-4000-8000-000000000002'
const ownerToken = async () => (await (await fetch('/projects/test-sign-in', { method: 'POST' })).json()).token as string
const api = createVideoApi({ tokenProvider: async () => 'owner', r184Ledger: true, r184Setup: true, ownerTokenProvider: ownerToken })
const keys = api.falKeys(project)
createRoot(document.getElementById('root')!).render(<FalKeys api={keys} signIn={ownerToken} onClose={() => { document.title = 'closed' }} openSetup={() => {}}
  setup={{ status: signal => api.ledgerSetupStatus(project, signal), stop: signal => api.ledgerSetupStop(project, signal),
    preview: (...a: [never, never, never]) => api.ledgerSetupPreview(project, ...a), run: (...a: [never, never, never, never]) => api.ledgerSetupRun(project, ...a) }} />)
