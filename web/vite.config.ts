import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The browser only talks to Vite; Vite forwards API calls to FastAPI on :8000.
// --mode demo builds a static copy (relative paths, saved answers from ./demo) for GitHub Pages.
export default defineConfig(({ mode }) => {
  const demo = mode === 'demo'
  return {
    plugins: [react()],
    base: demo ? './' : '/',
    publicDir: demo ? 'demo' : 'public',
    build: { outDir: demo ? 'dist-demo' : 'dist' },
    server: { port: 5180, proxy: demo ? undefined : { '/api': 'http://localhost:8000', '/health': 'http://localhost:8000' } },
    preview: { port: 5181 },
  }
})
