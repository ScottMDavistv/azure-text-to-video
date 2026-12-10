// Executes inside a real headless Chromium page against the React UI.
// All authentication and API responses are in-memory mocks; no Azure or Entra.
// Fixed phase codes only: never serialize the caught error or page content.
const checkpointCodes = new Set(['C42_MOUNT', 'C42_FOCUS', 'C42_ACCOUNT_SWITCH', 'C42_PROJECT_SWITCH', 'C42_PRIVATE_MEDIA', 'C42_LOGOUT', 'C42_POLL_PAUSE', 'C42_POLL_RESUME', 'C42_CANCELLED', 'C42_CREATE_HOLD', 'C42_CREATE_RECOVERY', 'C42_QUEUE_RECOVERY', 'C42_QUEUE_FAILURE', 'C42_RECOVERY_CONTENTION', 'C42_DENIED_RECOVERY', 'C42_FINAL_ACCOUNT'])
let checkpoint = 'C42_UNKNOWN'
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
const assert = (condition, message) => { if (!condition) throw new Error(message) }
async function until(test, label, timeout = 6000) {
  const start = Date.now()
  while (Date.now() - start < timeout) {
    if (test()) return
    await sleep(40)
  }
  throw new Error('Timeout: ' + label)
}
function click(label) {
  const button = [...document.querySelectorAll('button')]
    .find(b => b.textContent?.includes(label) && !b.disabled)
  assert(button, 'Button not found: ' + label)
  button.click()
}
function changeText(selector, value) {
  const input = document.querySelector(selector)
  assert(input, 'Missing input ' + selector)
  const proto = input instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(input, value)
  input.dispatchEvent(new Event('input', {bubbles:true}))
}
function result(ok) {
  const pre = document.createElement('pre')
  pre.id = 'race-result'
  pre.dataset.result = ok ? 'PASS' : 'FAIL'
  const code = checkpointCodes.has(checkpoint) ? checkpoint : 'C42_UNKNOWN'
  if (!ok) pre.dataset.checkpoint = code
  pre.textContent = ok ? 'PASS: ' + 'Explicit immutable same-ID recovery and one known-ID queue; denied retry held; unknown creation held without resubmit; cancelled terminal state; bounded polling/resume; Account A->B late submit, project switch, B->C MP4 URL revocation, C logout in-flight' : 'FAIL: ' + code
  document.body.append(pre)
}
async function run() {
  checkpoint = 'C42_MOUNT'
  await until(() => document.querySelector('.auth-tools'), 'App mounted')
  click('Sign in with Microsoft')
  await until(() => document.body.textContent.includes('Signed in: Account A'), 'Account A signed in')
  await until(() => document.querySelector('#secure-video-prompt'), 'SecureStudio mounted')
  checkpoint = 'C42_FOCUS'
  // Keyboard users receive a focusable error summary and associated prompt limit.
  document.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await until(() => document.activeElement?.id === 'secure-request-error', 'validation error focus')
  assert(document.querySelector('#secure-video-prompt').getAttribute('aria-describedby') === 'secure-prompt-limit', 'Prompt limit association absent')
  changeText('#secure-video-prompt', 'offline browser test')
  checkpoint = 'C42_ACCOUNT_SWITCH'
  // Two submit events before React updates disabled state must yield one mutation.
  const form = document.querySelector('form')
  form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await until(() => window.__racePending.length === 1, 'pending A submission')
  // Switch accounts before the A response completes. Its controller must abort,
  // and a late response must not resurrect the old job.
  window.__raceAccount = {homeAccountId:'account-B', name:'Account B', username:'b@example.test'}
  await until(() => document.body.textContent.includes('Signed in: Account B'), 'Account B switch')
  await until(() => window.__racePending[0].onAbort && !document.querySelector('video'), 'A request aborted')
  assert(document.body.textContent.includes('No authorized job in this session.'), 'A job leaked into B session')
  assert(!document.querySelector('video'), 'A video remained after switching to B')

  checkpoint = 'C42_PROJECT_SWITCH'
  // An in-flight project-A submission must not survive a project-ID edit.
  changeText('#secure-video-prompt', 'offline browser test')
  click('Submit authenticated job')
  await until(() => window.__racePending.length >= 2, 'pending project submission')
  changeText('#project-id', 'b7c6a845-cb0c-468c-9a18-1e9df0b20545')
  await until(() => document.querySelector('#project-id')?.value.startsWith('b7c6'), 'project changed')
  assert(document.body.textContent.includes('No authorized job in this session.'), 'Previous project job leaked')
  changeText('#project-id', 'c7e6a845-cb0c-468c-9a18-1e9df0b20545')
  await until(() => document.body.textContent.includes('Creation is paused for this project'), 'aborted dispatched create remains uncertain')
  changeText('#project-id', 'b7c6a845-cb0c-468c-9a18-1e9df0b20545')

  checkpoint = 'C42_PRIVATE_MEDIA'
  window.__raceMode = 'immediate'
  changeText('#secure-video-prompt', 'offline browser test')
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Review your request'), 'B draft review')
  click('Confirm prompt, duration and estimate')
  await until(() => document.body.textContent.includes('Status: completed'), 'B completed job')
  click('Retrieve private MP4')
  await until(() => document.querySelector('video[src^="blob:"]'), 'B private MP4 URL')
  const video = document.querySelector('video')
  const oldUrl = video.src
  window.__raceAccount = {homeAccountId:'account-C', name:'Account C', username:'c@example.test'}
  await until(() => document.body.textContent.includes('Signed in: Account C'), 'Account C switch')
  await until(() => !document.querySelector('video'), 'B video removed')
  assert(window.__raceRevoked.includes(oldUrl), 'Old Blob URL not revoked on account change')
  assert(document.body.textContent.includes('No authorized job in this session.'), 'B job leaked into C session')

  checkpoint = 'C42_LOGOUT'
  window.__raceMode = 'held'
  changeText('#secure-video-prompt', 'offline browser test')
  click('Submit authenticated job')
  await until(() => window.__racePending.length >= 3, 'pending C submission')
  click('Sign out')
  await until(() => !document.body.textContent.includes('Signed in: Account C'), 'logout clears C')
  assert(!document.querySelector('video'), 'Video remained after logout')
  assert(document.body.textContent.includes('No authorized job in this session.'), 'Job remained after logout')
  assert(window.__raceRequests.every(r => r.auth?.startsWith('Bearer offline-mocked-')),
    'Unexpected API credential or missing bearer token')
  checkpoint = 'C42_POLL_PAUSE'
  // Three failed reads pause automatic work, retaining the job. Resuming only reads.
  window.__raceMode = 'poll-failure'
  click('Sign in with Microsoft')
  await until(() => document.querySelector('#secure-video-prompt') && document.body.textContent.includes('Signed in:'), 'new fixture session')
  changeText('#secure-video-prompt', 'offline bounded polling test')
  click('Submit authenticated job')
  // R4 A22: the request is a draft; nothing queues until the owner confirms.
  const queuedBeforeReview = window.__raceQueueTargets.length
  await until(() => document.body.textContent.includes('Review your request'), 'draft review shown')
  await sleep(200)
  assert(window.__raceQueueTargets.length === queuedBeforeReview, 'Draft was queued before confirmation')
  click('Confirm prompt, duration and estimate')
  await until(() => document.body.textContent.includes('Automatic status checks paused'), 'bounded poll failure', 10000)
  const pausedRequests = window.__raceRequests.length
  const mutations = window.__raceRequests.filter(r => r.method === 'POST').length
  await sleep(3200)
  assert(window.__raceRequests.length === pausedRequests, 'Polling continued after pause')
  assert(document.body.textContent.includes('Status: queued'), 'Failed observation invented job failure')
  checkpoint = 'C42_POLL_RESUME'
  const resume = [...document.querySelectorAll('button')].find(b => b.textContent === 'Resume status checks')
  const statusHeading = document.querySelector('#secure-job-heading')
  assert(resume && statusHeading, 'Resume focus targets missing')
  assert(statusHeading.tabIndex === -1, 'Status heading added a tab stop')
  resume.focus()
  assert(document.activeElement === resume, 'Resume button did not receive focus')
  const pendingPolls = window.__racePending.length
  window.__raceMode = 'held'
  // Programmatic activation exercises the same click handler; native Enter,
  // Space and Tab behavior requires the separate trusted browser driver.
  resume.click()
  assert(document.activeElement === statusHeading, 'Explicit resume lost focus before button removal')
  await until(() => window.__racePending.length === pendingPolls + 1, 'held resumed status read')
  const firstRead = window.__raceRequests.at(-1)
  assert(firstRead.method === 'GET' && firstRead.url.endsWith('/jobs/' + window.__raceUuid), 'Resume did not issue the expected status read')
  const statusResponse = status => new Response(JSON.stringify({
    job_id: window.__raceUuid, prompt: window.__raceJobPrompt, status,
    created_at: '2026-11-17T00:00:00Z'
  }), {headers: {'Content-Type': 'application/json'}})
  window.__racePending[pendingPolls].resolve(statusResponse('processing'))
  await until(() => document.body.textContent.includes('Status: processing'), 'nonterminal resumed status committed')
  assert(document.activeElement === statusHeading, 'Active polling moved status focus')
  const nextControl = [...document.querySelectorAll('button,input,textarea,a[href],[tabindex]')]
    .find(el => el.tabIndex >= 0 && !el.disabled && (statusHeading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))
  assert(nextControl === document.querySelector('.scene'), 'Unexpected subsequent tab destination')
  nextControl.focus()
  await until(() => window.__racePending.length === pendingPolls + 2, 'next active status read')
  assert(document.body.textContent.includes('Status: processing'), 'Job became terminal before active focus check')
  assert(document.activeElement === nextControl, 'Active polling stole operator focus')
  const nextRead = window.__raceRequests.at(-1)
  assert(nextRead.method === 'GET' && nextRead.url === firstRead.url, 'Active poll changed the job or operation')
  assert(window.__raceRequests.filter(r => r.method === 'POST').length === mutations, 'Active status resume retried a mutation')
  window.__raceMode = 'immediate'
  window.__racePending[pendingPolls + 1].resolve(statusResponse('completed'))
  await until(() => document.body.textContent.includes('Status: completed'), 'explicit status resume')
  assert(document.activeElement === nextControl, 'Completion stole operator focus')
  await sleep(3200)
  assert(document.activeElement === nextControl, 'Background update stole operator focus')
  assert(window.__raceRequests.filter(r => r.method === 'POST').length === mutations, 'Status resume retried a mutation')
  checkpoint = 'C42_CANCELLED'
  window.__raceMode = 'cancelled'
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Review your request'), 'cancelled draft review')
  click('Confirm prompt, duration and estimate')
  await until(() => document.body.textContent.includes('Status: cancelled'), 'cancelled job visible')
  assert(document.body.textContent.includes('No video is available for this job.'), 'Cancellation guidance absent')
  assert(!document.querySelector('video'), 'Cancelled job retained preview')
  assert(![...document.querySelectorAll('button')].some(b => /Retrieve private MP4|Retry synthetic queue/.test(b.textContent)), 'Cancelled job offered unavailable actions')
  const cancellationRequests = window.__raceRequests.length
  await sleep(3200)
  assert(window.__raceRequests.length === cancellationRequests, 'Cancelled job continued polling')
  checkpoint = 'C42_CREATE_HOLD'
  window.__raceMode = 'create-uncertain'
  changeText('#secure-video-prompt', 'Preserved uncertain prompt')
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Creation is paused for this project'), 'unknown create hold', 35000)
  assert(document.body.textContent.includes('Status: cancelled'), 'Last confirmed job reference was lost')
  assert(document.body.textContent.includes('not the uncertain creation request'), 'Old job misidentified as uncertain request')
  assert(window.__raceDurableRows.length === 1, 'Missing or duplicate fixture commit')
  assert(window.__raceDurableRows[0].prompt === 'Preserved uncertain prompt', 'Stored prompt changed')
  assert(document.querySelector('#secure-video-prompt').value === 'Preserved uncertain prompt', 'Owner prompt lost')
  assert(!window.__raceRequests.some(r => r.url.includes(window.__raceDurableRows[0].job_id)), 'Unknown job was queued or polled')
  assert(window.__raceHistoryReads.every(row => !row.url.endsWith('/studio-admin/access')),
    'normal Studio navigation never probes an Admin-only route')
  assert(window.__raceHistoryReads.length > 0 && window.__raceHistoryReads.every(r => r.auth?.startsWith('Bearer offline-mocked-')),
    'Background history and capability reads lost their scoped identity')
  const unknownRequests = window.__raceRequests.length
  document.querySelector('form').dispatchEvent(new Event('submit', { bubbles:true, cancelable:true }))
  await sleep(100)
  assert(window.__raceRequests.length === unknownRequests, 'Unknown create allowed a duplicate submit')
  const originalProject = document.querySelector('#project-id').value
  changeText('#project-id', 'd7c6a845-cb0c-468c-9a18-1e9df0b20545')
  await until(() => !document.body.textContent.includes('Creation is paused for this project'), 'no pending state in another project')
  changeText('#project-id', originalProject)
  await until(() => document.body.textContent.includes('Creation is paused for this project'), 'project hold survives switching')
  checkpoint = 'C42_CREATE_RECOVERY'
  changeText('#secure-video-prompt', 'Edited draft must not replace original')
  window.__raceMode = 'create-recover'
  const queueCount = window.__raceQueueTargets.length
  const retry = [...document.querySelectorAll('button')].find(b => b.textContent === 'Retry original creation once')
  retry.click(); retry.click()
  await until(() => document.body.textContent.includes('Status: draft') && !document.body.textContent.includes('Creation is paused for this project'), 'explicit original creation recovery')
  assert(window.__raceDurableRows.length === 1, 'Replay inserted a second row')
  const stored = window.__raceDurableRows[0]
  const attempts = window.__raceRequests.filter(r => r.body && JSON.parse(r.body).operation_id === stored.operation_id)
  assert(attempts.length === 2 && attempts.every(r => JSON.parse(r.body).prompt === stored.prompt && r.url === stored.project_path && r.auth === attempts[0].auth), 'Retry changed operation, project or submitted prompt')
  assert(document.body.textContent.includes(stored.job_id), 'Recovered ID not shown')
  assert(window.__raceQueueTargets.length === queueCount, 'Recovery auto-queued')
  checkpoint = 'C42_QUEUE_RECOVERY'
  // The recovered draft is queued only through the owner's explicit confirmation.
  const queueButton = [...document.querySelectorAll('button')].find(b => b.textContent === 'Confirm prompt, duration and estimate')
  queueButton.click(); queueButton.click()
  await until(() => document.body.textContent.includes('Status: queued'), 'explicit recovered-ID queue')
  await sleep(100)
  assert(window.__raceQueueTargets.length === queueCount + 1 && window.__raceQueueTargets.at(-1) === stored.job_id, 'Recovered job queued twice or wrong ID')
  assert(window.__raceConfirms.filter(id => id === stored.job_id).length === 1, 'Recovered draft confirmed twice')
  window.__raceAccount = {homeAccountId:'account-D', name:'Account D', username:'d@example.test'}
  await until(() => document.body.textContent.includes('Signed in: Account D'), 'new account after uncertain create')
  assert(!document.body.textContent.includes('Creation is paused for this project'), 'Old pending state carried into another account')
  assert(!document.body.textContent.includes('Status: cancelled'), 'Old confirmed job carried into another account')
  // Known-ID queue failure is distinct: retain that confirmed job and its prompt.
  checkpoint = 'C42_QUEUE_FAILURE'
  window.__raceMode = 'queue-failure'
  changeText('#secure-video-prompt', 'Known job queue failure')
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Review your request'), 'queue-failure draft review')
  click('Confirm prompt, duration and estimate')
  await until(() => document.body.textContent.includes('The job was saved.'), 'known queue failure')
  assert(document.body.textContent.includes(window.__raceUuid), 'Known job ID lost on queue failure')
  assert(!document.body.textContent.includes('Creation is paused for this project'), 'Queue failure misclassified as unknown creation')
  assert(document.querySelector('#secure-video-prompt').value === 'Known job queue failure', 'Known job prompt lost')
  checkpoint = 'C42_DENIED_RECOVERY'
  window.__raceMode = 'create-uncertain-fast'
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Creation is paused for this project'), 'negative recovery fixture')
  // Re-review 3, R4-03: contention during recovery keeps the hold and offers
  // recovery again (the original may still commit); a later recovery then
  // returns the original, committed draft.
  checkpoint = 'C42_RECOVERY_CONTENTION'
  window.__raceMode = 'recover-contention'
  click('Retry original creation once')
  await until(() => document.body.textContent.includes('the project stays on hold'), 'recovery contention')
  assert(document.body.textContent.includes('Creation is paused for this project'), 'Contention released the uncertain hold')
  const againRetry = [...document.querySelectorAll('button')].find(b => b.textContent === 'Retry original creation once')
  assert(againRetry && !againRetry.disabled, 'Recovery not offered again after contention')
  // Re-review 4: a duplicate answer during recovery is attempt-level too.
  window.__raceMode = 'recover-duplicate'
  againRetry.click()
  await until(() => document.body.textContent.includes('matched an earlier job'), 'recovery duplicate')
  assert(document.body.textContent.includes('Creation is paused for this project'), 'Duplicate released the uncertain hold')
  assert(!document.querySelector('[role="alertdialog"]'), 'Recovery duplicate opened the create-another dialog')
  await until(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent === 'Retry original creation once'); return b && !b.disabled }, 'recovery offered again after duplicate')
  window.__raceMode = 'create-recover'
  againRetry.click()
  await until(() => document.body.textContent.includes('Status: draft') && !document.body.textContent.includes('Creation is paused for this project'), 'recovery after contention')
  checkpoint = 'C42_DENIED_RECOVERY'
  window.__raceMode = 'create-uncertain-fast'
  changeText('#secure-video-prompt', 'Second uncertain create for denial')
  click('Submit authenticated job')
  await until(() => document.body.textContent.includes('Creation is paused for this project'), 'negative recovery fixture 2')
  window.__raceMode = 'recover-denied'
  click('Retry original creation once')
  await until(() => document.body.textContent.includes('You do not have permission'), 'recovery denial')
  const deniedRetry = [...document.querySelectorAll('button')].find(b => b.textContent === 'Retry original creation once')
  assert(deniedRetry.disabled, 'Denied retry was offered repeatedly')
  assert(document.body.textContent.includes('Creation is paused for this project'), 'Denied recovery unblocked a new creation')
  const deniedCalls = window.__raceRequests.length
  deniedRetry.click()
  await sleep(100)
  assert(window.__raceRequests.length === deniedCalls, 'Denial auto-reposted')
  checkpoint = 'C42_FINAL_ACCOUNT'
  window.__raceAccount = {homeAccountId:'account-E', name:'Account E', username:'e@example.test'}
  await until(() => document.body.textContent.includes('Signed in: Account E'), 'account switch after denied recovery')
  assert(!document.body.textContent.includes('Creation is paused for this project'), 'Pending recovery crossed accounts')
  assert(![...document.querySelectorAll('button')].some(b => b.textContent === 'Retry original creation once'), 'Prior account recovery action remained')
  result(true)
}
run().catch(() => result(false))
