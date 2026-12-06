// Local operator proxy only. An absent mode retains the established loopback route.
// An A18 mode must have an exact, approved host. Never silently fall back.
const localTarget = 'http://127.0.0.1:8000'
const a18Origin = /^https:\/\/ca-textvideo-api-priv\.[a-z0-9-]+\.[a-z0-9-]+\.azurecontainerapps\.io$/

export function studioProxy(env) {
  const mode = env.VIDEO_RENDER_STUDIO_API_MODE ?? 'local'
  const target = env.VIDEO_RENDER_STUDIO_API_TARGET
  const approved = env.VIDEO_RENDER_STUDIO_APPROVED_API_ORIGIN
  if (mode === 'local' && target === undefined && approved === undefined) {
    return { target: localTarget, changeOrigin: false }
  }
  if (mode !== 'a18' || typeof target !== 'string' || target !== approved ||
      !a18Origin.test(target) || new URL(target).origin !== target) {
    throw new Error('Studio API route is not the exact approved A18 origin')
  }
  return { target, changeOrigin: true, secure: true, ws: false }
}
