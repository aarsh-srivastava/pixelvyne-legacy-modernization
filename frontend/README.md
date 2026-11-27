# PixelVyne dashboard (React + Vite + TypeScript)

The screens for the end-to-end flow: projects, upload, start and follow a migration, results
(objects, readiness, tickets), report download, run history and ticket detail.

    npm ci
    npm run dev        # http://localhost:5173, /api proxied to the API (PV_API_URL, default http://localhost:8000)
    npm test           # component tests; they read backend/tests/fixtures/migration_run_sample.json
    npm run build      # dist/, served by deploy/ next to the API

Rule (agreed): the run is the contract's MigrationRun, shown as it comes. No second list of
statuses, no reshaping: src/status.ts only maps statuses to the agreed words.
