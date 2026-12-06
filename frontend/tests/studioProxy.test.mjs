import { test } from 'node:test'
import assert from 'node:assert/strict'
import { studioProxy } from '../studioProxy.mjs'

const pinned = 'https://ca-textvideo-api-priv.demo-geo.eastus.azurecontainerapps.io'
const env = (target, approved = target) => ({
  VIDEO_RENDER_STUDIO_API_MODE: 'a18',
  VIDEO_RENDER_STUDIO_API_TARGET: target,
  VIDEO_RENDER_STUDIO_APPROVED_API_ORIGIN: approved,
})

test('local Studio keeps the established loopback default, without cloud configuration', () => {
  assert.deepEqual(studioProxy({}), { target: 'http://127.0.0.1:8000', changeOrigin: false })
  assert.throws(() => studioProxy({ VIDEO_RENDER_STUDIO_API_TARGET: pinned }))
})

test('only the exact approved A18 origin can be used for the same-origin proxy', () => {
  assert.deepEqual(studioProxy(env(pinned)), { target: pinned, changeOrigin: true, secure: true, ws: false })
  for (const invalid of [
    env(pinned, 'https://other.azurecontainerapps.io'), env(pinned + '/'),
    env(pinned + '?x=1'), env(pinned + '\n'), env(pinned + ':8443'), env(pinned + '.other.test'),
    env('http://127.0.0.1:8000'), env('https://ca-textvideo-api-dev.demo-geo.eastus.azurecontainerapps.io'),
    { VIDEO_RENDER_STUDIO_API_MODE: 'a18' },
  ]) assert.throws(() => studioProxy(invalid))
})
