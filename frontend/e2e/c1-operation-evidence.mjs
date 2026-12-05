// Test-only evidence gates. Nothing here changes the application or its egress policy.
const permissionSuccess = 'Delegated API permission acquired. User provisioning is still required.'
const microsoftAuthority = 'https://login.microsoftonline.com'

// Keep supervised and synthetic token-acquisition coverage without putting
// an API-permission button on normal Studio. This control exists only in a
// Playwright page and never serializes the returned token.
export async function mountPermissionProbe(page) {
  await page.evaluate(async () => {
    const { acquireApiToken } = await import('/src/entraAuth.ts')
    const button = document.createElement('button')
    button.id = 'c1-permission-probe'
    button.textContent = 'Run isolated API permission probe'
    const status = document.createElement('p')
    status.id = 'c1-permission-status'
    status.textContent = 'API permission not checked.'
    button.addEventListener('click', async () => {
      button.disabled = true
      status.textContent = 'Checking API permission.'
      try {
        if (!await acquireApiToken()) throw new Error('No delegated access')
        status.textContent = 'Delegated API permission acquired. User provisioning is still required.'
      } catch {
        status.textContent = 'API permission request failed. Check consent and registration.'
      } finally { button.disabled = false }
    })
    document.body.append(button, status)
  })
  return { button: page.locator('#c1-permission-probe'), status: page.locator('#c1-permission-status') }
}

export async function requireFreshPermission(button, status, expect) {
  // The previous silent probe calls MSAL directly and does not update the UI.
  // If success is already showing, this click cannot prove it caused that text.
  const before = (await status.textContent({ timeout: 5000 }))?.trim()
  if (!before || before === permissionSuccess) {
    throw new Error('Cannot establish a fresh API permission result')
  }
  await button.click()
  await expect(status).toHaveText(permissionSuccess)
  await expect(button).toBeEnabled()
}

export async function requireMicrosoftPopupOrigin(popup, timeout = 15000) {
  try {
    await popup.waitForURL(url => url.origin === microsoftAuthority, {
      waitUntil: 'commit',
      timeout,
    })
    // Verify the actual document origin, not merely a requested navigation URL.
    // Export only a boolean and discard errors that could include OAuth URLs.
    const reached = await popup.evaluate(expected => window.location.origin === expected,
      microsoftAuthority)
    if (reached === true && !popup.isClosed()) return
  } catch {
    // Report a fixed message below.
  }
  throw new Error('Microsoft authority was not verified before popup cancellation')
}
