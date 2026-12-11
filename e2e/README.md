# PixelVyne browser tests (Playwright)

51 end-to-end tests that drive the web app in a real browser. This is **QA tooling only**:
- it is not part of the app build, and it sits outside `frontend/`, so the frontend's lint, unit tests and build never see it;
- it changes no application code;
- GitHub CI does not run it yet (see "Not covered yet").

| Project | Tests | Frontend | Backend |
|---|---|---|---|
| `demo-journey`, then `demo-edge` | 37 (`demo.journey`, `demo.edge`) | dev no-login switch on | logins off (`PV_ENV=development`) |
| `full` | 14 (`full.auth`) | normal build, sign-in page | `AUTH_ENABLED=true`, three test users |

## Run

```bash
cd e2e
npm ci
npx playwright install chromium     # once per machine
npm test                            # both projects; or: npm run test:demo / npm run test:full
npm run list                        # load every test file without running anything (quick setup check)
```

On Windows (PowerShell), set the variables first, then run the same commands:

```powershell
cd e2e
npm ci
npx playwright install chromium
$env:PV_E2E_USERS_FILE = "C:\path\outside\the\repo\test_users.json"
$env:PV_FIXES_APPLIED = "1"          # only when the frontend includes patches 09-11
npm test
```

Results land in `results/`, which git ignores:
- `results/html` is the report;
- `results/results.json` is the raw results;
- `results/artifacts` holds the screenshots.

`python summarize.py` prints one line per test.

## Settings

Every location comes from an environment variable, so the suite runs from any folder on Windows, Linux or macOS. The defaults suit this repository and the usual local ports.

| Variable | Default | Used for |
|---|---|---|
| `PV_E2E_SAMPLES_DIR` | `<repo>/samples/oracle`, found relative to this folder | the Oracle files the tests upload |
| `PV_E2E_USERS_FILE` | none: **required** for `full` | JSON with the three test users (below). Never commit it |
| `PV_E2E_DEMO_URL` | `http://localhost:5173` | demo frontend |
| `PV_E2E_FULL_URL` | `http://localhost:5175` | full frontend |
| `PV_E2E_DEMO_API_URL` | `http://localhost:18000` | demo backend (one test reads its OpenAPI document) |
| `PV_FIXES_APPLIED` | unset | set to `1` when the frontend includes patches 09–11 (PR #16). Unset, 2 tests expect the old breadcrumb text |

The users file looks like this. The suite checks its shape before any test runs:

```json
{ "admin":    { "email": "...", "password": "..." },
  "engineer": { "email": "...", "password": "..." },
  "viewer":   { "email": "...", "password": "..." } }
```

Create the users with `python scripts/create_user.py <email> --role <role>` against the full environment's app database.

If the samples folder or the users file is missing, or the users file has the wrong shape, the run stops at once with a message naming the setting. `demo-edge` runs after `demo-journey`, because its run, ticket and layout tests use the completed run the journey creates. On a fresh database those tests fail with a clear message if that run is missing; they never skip silently.

## The two environments

Start them before running the tests:
- **demo:** backend with `PV_ENV=development` (logins off) on port 18000, plus its Celery worker. A frontend with the local no-login switch (`VITE_PV_DEV_NO_AUTH=1`) runs on 5173, with `PV_API_URL=http://localhost:18000`. The switch is a local development patch and is not in this repository.
- **full:** backend with `AUTH_ENABLED=true` on port 18100, plus its own Celery worker and app database. The normal frontend runs on 5175, with `PV_API_URL=http://localhost:18100`.

Both use recorded Oracle answers. No live Oracle and no Gemini key are needed.

## Not covered yet

- **GitHub CI:** running these tests there needs PostgreSQL, Redis, two backends, two workers and two frontends inside the job. That is a separate decision.
- **Windows:** the code uses only `path.join` / `path.resolve` and environment variables. A run on Windows has not been done yet.
