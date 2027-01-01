// Builds the page to one HTML file without other files, so it can be opened from a small local server.
// npx vite build --config sign-in-check/vite.config.ts
import { defineConfig, type Plugin } from 'vite'

const oneFile: Plugin = {
  name: 'one-file',
  enforce: 'post',
  generateBundle(_, bundle) {
    const html = bundle['index.html']
    if (html?.type !== 'asset') return
    let text = String(html.source)
    for (const [name, chunk] of Object.entries(bundle)) {
      if (chunk.type !== 'chunk') continue
      const code = chunk.code.replace(/<\/(script)/gi, '<\\/$1')
      text = text.replace(/<script[^>]*src="[^"]*"[^>]*><\/script>/, '')
        .replace('</body>', () => `<script type="module">${code}</script>\n</body>`)
      delete bundle[name]
    }
    html.source = text
  },
}

export default defineConfig({
  root: 'sign-in-check',
  base: './',
  plugins: [oneFile],
  build: { outDir: 'dist', emptyOutDir: true, modulePreload: false },
  server: { host: '127.0.0.1', port: 5173, strictPort: true },
})
