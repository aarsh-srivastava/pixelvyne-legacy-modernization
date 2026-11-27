/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development the dashboard talks to the API through Vite's proxy (no CORS needed);
// in a hosted build it is served from the same origin as /api (deploy/).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': process.env.PV_API_URL ?? 'http://localhost:8000' },
    fs: { allow: ['..'] },   // tests read the run fixture from backend/tests/fixtures (never a copy)
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
  },
})
