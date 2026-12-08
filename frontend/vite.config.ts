import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { studioProxy } from './studioProxy.mjs'

// Same-origin local Studio. Configure the exact A18 destination without
// rebuilding the browser artifact or broadening the Entra redirect URL.
const loopback = {
  host: '127.0.0.1',
  port: 5173,
  strictPort: true,
  proxy: { '^/projects(?:/|[?]|$)': studioProxy(process.env) },
} as const

export default defineConfig({
  plugins: [react()],
  server: loopback,
  preview: loopback,
})
