// R91 demo only: the real Studio page from source, on this computer, with the demo sign-in and the demo API.
import { resolve } from 'node:path'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'

const port = Number(process.argv[2]), here = import.meta.dirname, frontend = resolve(here, '..')
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Expected the demo API port')
for (const name of ['VITE_ENABLE_AUTHENTICATED_JOURNEY', 'VITE_ENABLE_LONG_VIDEO_DRAFT', 'VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES',
  'VITE_ENABLE_LONG_VIDEO_EXPORT', 'VITE_ENABLE_R184_LEDGER', 'VITE_ENABLE_STUDIO_PROJECT_PICKER', 'VITE_ENABLE_STUDIO_PAGES', 'VITE_ENABLE_FILM_VERSIONS', 'VITE_ENABLE_R184_SETUP',
  'VITE_ENABLE_WORK_IDS', 'VITE_ENABLE_MONEY_APART', 'VITE_ENABLE_FAL_KEYS'])   // 5.5: as in the build r55; each shows only when the server has it on
  process.env[name] = 'true'
process.env.VITE_VIDEO_PROJECT_ID = ''
process.env.VITE_VIDEO_API_ORIGIN = ''
const server = await createServer({
  configFile: false, root: frontend, plugins: [react()], logLevel: 'error',
  cacheDir: process.env.DEMO_CACHE_DIR,
  resolve: { alias: [{ find: /^\.\/entraAuth$/, replacement: resolve(here, 'demoAuth.mjs') }] },
  server: { host: '127.0.0.1', port: 0, fs: { allow: [frontend, here] },
    proxy: { '/projects': { target: 'http://127.0.0.1:' + port } } },
})
await server.listen()
console.log(server.httpServer.address().port)
