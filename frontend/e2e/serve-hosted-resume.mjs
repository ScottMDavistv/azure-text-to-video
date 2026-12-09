// Local, fake-auth test fixture server. No proxy or real API is configured.
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { resolve } from 'node:path'

process.env.VITE_ENABLE_AUTHENTICATED_JOURNEY = 'true'
process.env.VITE_ENABLE_STUDIO_PROJECT_PICKER = 'true'
process.env.VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP = 'false'
process.env.VITE_VIDEO_API_ORIGIN = ''
const fixtureMode = process.argv[2]
if (fixtureMode && !['accepted', 'uncertain'].includes(fixtureMode)) throw Error('Unexpected fixture mode')
const project = '72300000-1234-4abc-8abc-01234567890a'
const owner = '82300000-1234-4abc-8abc-01234567890a'
const job = '92300000-1234-4abc-8abc-01234567890a'
const root = '/projects/' + project
const exactJob = root + '/jobs/' + job
const created_at = '2026-12-08T22:54:57Z'
let status = 'created'
let queueAttempts = 0
const fixture = {
  name: 'local-hosted-queue-fixtures',
  configureServer(server) {
    if (!fixtureMode) return
    server.middlewares.use((req, res, next) => {
      const send = (code, data) => {
        res.statusCode = code
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify(data))
      }
      const { pathname } = new URL(req.url ?? '/', 'http://localhost')
      if (pathname === '/fixture-result' && req.method === 'GET') return send(200, { mode: fixtureMode, status, queueAttempts, job })
      if (!pathname.startsWith('/projects/')) return next()
      if (req.headers.authorization !== 'Bearer offline-mocked-account-A') return send(401, {})
      if (req.method === 'GET') {
        if (pathname === '/projects/studio-projects') return send(200, { projects: [{ id: project, name: 'Fixture project', owner_id: owner }] })
        if (pathname === root + '/limits' || pathname === root + '/paid-limits') {
          const limits = { project_id: project, project_limit_cents: 1000,
            project_available_cents: 1000, global_available_cents: 5000, available_cents: 1000,
            duration_limit_s: 30, remaining_duration_s: 30, paid_path_enabled: true }
          if (pathname.endsWith('/paid-limits')) {
            limits.paid_clip_options = [5, 10, 15].map(duration_s => ({ duration_s, estimated_cents: duration_s * 10 }))
          }
          return send(200, limits)
        }
        if (pathname === root + '/jobs') return send(200, { jobs: [{ job_id: job, status, created_at }], next_after: null })
        if (pathname === exactJob) return send(200, { job_id: job, owner_id: owner, status, prompt: 'Fixture street scene',
          created_at, profile: 'wan26-single-5s-720p-v1', duration_s: 5, estimated_cents: 50,
          draft_version: 1, prompt_sha256: 'a'.repeat(64) })
      } else if (req.method === 'POST' && pathname === exactJob + '/queue') {
        queueAttempts++
        if (queueAttempts > 1) return send(409, { detail: 'Duplicate fixture attempt' })
        if (fixtureMode === 'uncertain') return send(503, { detail: 'Fixture ambiguous queue outcome' })
        status = 'queued'
        return send(200, { job_id: job, status, dispatched: false })
      }
      return send(403, {})
    })
  },
}

const server = await createServer({
  configFile: false,
  plugins: [react(), fixture, {
    name: 'offline-hosted-resume-origin',
    enforce: 'pre',
    transform(source, id) {
      if (!id.endsWith('/src/entraAuthCore.ts')) return
      const pattern = /export const STUDIO_OWNER_V43_ORIGIN =\s*'https:\/\/[^']+'/
      if (!pattern.test(source)) throw Error('Missing exact Studio origin constant')
      return source.replace(pattern, 'export const STUDIO_OWNER_V43_ORIGIN = window.location.origin')
    },
  }],
  resolve: { alias: [{ find: /^\.\/entraAuth$/, replacement: resolve('e2e/fakeAuth.mjs') }] },
  server: { host: '127.0.0.1', port: 0, hmr: false },
  logLevel: 'error',
})
await server.listen()
console.log(server.httpServer.address().port)
