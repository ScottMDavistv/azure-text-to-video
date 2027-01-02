// R208: a local page that shows what Microsoft reports about a sign-in. Not part of Studio; Studio's build never has it.
// It uses Studio's own sign-in code, so what is seen here is what Studio will do. Tokens stay in local variables.
import { InteractionRequiredAuthError, PublicClientApplication } from '@azure/msal-browser'
import { apiScopes, ledgerOwnerScopes, tenantId } from '../src/entraAuth.ts'
import { createEntraAuth } from '../src/entraAuthCore.ts'
import { facts, judge, verdict, type Facts, type Point } from './judge.mjs'

const auth = createEntraAuth({
  clientId: '6d5e9e96-8be6-445c-9176-3b67d020612c',
  tenantId,
  apiScopes,
  getOrigin: () => window.location.origin,
  createClient: (config) => new PublicClientApplication(config),
  isInteractionRequired: (error) => error instanceof InteractionRequiredAuthError,
})
const APIS = [['Studio API', apiScopes], ['Ledger', ledgerOwnerScopes]] as const

const el = (id: string) => document.getElementById(id) as HTMLElement
const button = (id: string) => el(id) as HTMLButtonElement
const say = (text: string) => { el('status').textContent = text }
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms))
const readBoth = async () => {
  const out: Facts[] = []
  for (const [, scopes] of APIS) out.push(facts((await auth.acquireScopedToken([...scopes])).accessToken))
  return out
}

let before: Facts[] = []
let renewed: Facts[] = []
let apis: { api: string; tokenVersion: string; problems: string[]; methods: string[] | null; points: Point[] }[] = []

async function step(id: string, work: () => Promise<void>) {
  button(id).disabled = true
  try {
    await work()
  } catch (error) {
    // Only the kind of the error: Microsoft's own text can hold an account name.
    const code = (error as { errorCode?: unknown }).errorCode
    say(`It did not work (${typeof code === 'string' && /^[a-z_]{1,60}$/.test(code) ? code : 'unknown reason'}). You can press the button again.`)
    button(id).disabled = false
  }
}

button('first').onclick = () => step('first', async () => {
  await auth.signIn()
  before = await readBoth()
  say('Signed in. Please wait 10 seconds.')
  await wait(10_000)
  renewed = await readBoth()
  button('again').disabled = false
  say('Now press "Sign in again" and watch what Microsoft asks for.')
})

button('again').onclick = () => step('again', async () => {
  const pressedAt = Date.now() / 1000
  await auth.signInAgain([...ledgerOwnerScopes])
  const again = await readBoth()
  apis = APIS.map(([api], i) => ({ api, tokenVersion: again[i].version, problems: [...new Set([before[i], renewed[i], again[i]].flatMap((f) => f.problems))], methods: again[i].methods,
    points: judge({ before: before[i], renewed: renewed[i], again: again[i], pressedAt }) }))
  button('yes').disabled = button('no').disabled = false
  say('Last question: did Microsoft ask for the second factor just now?')
})

function finish(secondFactorAskedAgain: boolean) {
  button('yes').disabled = button('no').disabled = true
  const result = apis.every((a) => verdict(a.points, secondFactorAskedAgain) === 'PASS') ? 'PASS' : 'HOLD'
  el('result').hidden = false
  el('result').textContent = JSON.stringify(
    { check: 'R208 sign-in check', shows: 'what Microsoft put into the tokens; that our server accepts them is proven separately', at: new Date().toISOString(), result, secondFactorAskedAgain, apis }, null, 2)
  say(`Finished: ${result}. Copy the text below.`)
}
button('yes').onclick = () => finish(true)
button('no').onclick = () => finish(false)
