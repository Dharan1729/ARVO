import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Dev server proxies /api → FastAPI and /tiles → Martin so the browser sees one origin
// (session cookie works for <img> chips; no CORS needed). nginx does the same in production.
const API = process.env.LLW_API_URL ?? 'http://127.0.0.1:8000'
const TILES = process.env.LLW_TILES_URL ?? 'http://127.0.0.1:3001'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: API, changeOrigin: true, rewrite: (p) => p.replace(/^\/api/, '') },
      '/tiles': { target: TILES, changeOrigin: true, rewrite: (p) => p.replace(/^\/tiles/, '') },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
    rollupOptions: { output: { manualChunks: { maplibre: ['maplibre-gl'] } } },
  },
})
