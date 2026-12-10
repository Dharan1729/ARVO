import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import type { IncomingMessage, ServerResponse } from 'node:http'

// Dev server proxies /api → FastAPI and /tiles → Martin so the browser sees one origin
// (session cookie works for <img> chips; no CORS needed). nginx does the same in production.
const API = process.env.LLW_API_URL ?? 'http://127.0.0.1:8000'
const TILES = process.env.LLW_TILES_URL ?? 'http://127.0.0.1:3001'

// /tiles requires a signed-in user here too (as nginx auth_request does): the API's /auth/check decides.
// Results are cached per credential for 60 s so a map pan does not hit the API for every tile.
const authCache = new Map<string, { ok: boolean; until: number }>()
async function tilesAuth(req: IncomingMessage, res: ServerResponse | undefined): Promise<string | undefined> {
  const cookie = req.headers.cookie ?? ''
  const authorization = (req.headers.authorization as string | undefined) ?? ''
  const key = `${cookie}|${authorization}`
  const now = Date.now()
  let hit = authCache.get(key)
  if (!hit || hit.until < now) {
    let ok = false
    try {
      const r = await fetch(`${API}/auth/check`, { headers: { cookie, authorization } })
      ok = r.status === 204 || r.status === 200
    } catch { ok = false }
    hit = { ok, until: now + 60_000 }
    if (authCache.size > 500) authCache.clear()
    authCache.set(key, hit)
  }
  if (hit.ok || !res) return undefined
  res.statusCode = 401
  res.end('authentication required')
  return req.url ?? '/'          // string + ended response → Vite stops here
}

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: API, changeOrigin: true, rewrite: (p) => p.replace(/^\/api/, '') },
      '/tiles': {
        target: TILES, changeOrigin: true, rewrite: (p) => p.replace(/^\/tiles/, ''),
        bypass: (req, res) => tilesAuth(req, res),
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
    rollupOptions: { output: { manualChunks: { maplibre: ['maplibre-gl'] } } },
  },
})
