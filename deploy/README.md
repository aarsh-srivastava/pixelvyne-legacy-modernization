# Hosting PixelVyne on one server

A hosted stack for checkpoint 1 (the sample through the hosted app, with logins). One Linux VM
with Docker; Caddy in front gets the HTTPS certificate itself. Nothing but ports 80 and 443 is
published. The developer stack (`docker-compose.yml` at the root) is separate and unchanged.

| Container | What it is |
| --- | --- |
| `web` | Caddy: the built dashboard, HTTPS, security headers, `/api` forwarded to `api` |
| `api` | FastAPI (2 workers); runs `alembic upgrade head` at start |
| `worker` | Celery: migration runs and fix checks |
| `app-db` | PostgreSQL 16: projects, files, runs, fixes, users, audit (backed up) |
| `target-db` | PostgreSQL 16: each run's throwaway test database (not backed up) |
| `redis` | the job queue (nothing persisted) |

## First install

1. A VM (2 vCPU, 4 GB RAM, 40 GB disk is plenty for the sample) with Docker Engine and the
   compose plugin, and a DNS name pointing at it. Open ports 80 and 443 only.
2. Clone the repository to `/opt/pixelvyne`, then `cp deploy/env.prod.example deploy/env.prod`
   and fill in every value. Generate passwords with `openssl rand -base64 24`; the same
   password goes in `APP_DB_PASSWORD` and in `APP_DATABASE_URL` (likewise for the target).
   `chmod 600 deploy/env.prod`. It is in `.gitignore`: never commit it.
3. Start: `docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod up -d --build`
4. The first admin:
   `docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod exec api python scripts/create_user.py you@example.com --name "Your Name" --role admin`
   It asks for the password twice (12+ characters). Everyone else is added on the Users screen.
5. Open `https://<PV_DOMAIN>`, sign in, upload the sample, run it.

## Every day

* Backups: `deploy/backup.sh` from cron (it keeps 14 days in `deploy/backups/`); copy that folder
  off the server too. **Test a restore once** with `deploy/restore.sh <file>` on a spare VM.
* Alerts: set `ALERT_WEBHOOK_URL` to a Slack, Teams or Google Chat incoming webhook; a failed
  run, a stale run and a fix check that could not run post there. Logs: `docker compose ... logs -f api worker`
  (JSON, credentials redacted).
* Upgrade: `git pull`, then the same `up -d --build`. Alembic migrates the database at start.
  Take a backup first.

## What this stack is not (yet)

* **Development mode.** `PV_ENV=development` runs migrations with the demo engine: the sample
  system, Oracle's recorded answers, Gemini off. That is checkpoint 1. A customer's live Oracle
  needs live Oracle mode, which waits for its approval; Gemini needs its own approval and key.
* **One server.** No high availability; production v1 adds monitoring, tested restores and
  upgrades without downtime (plan, Phase 3).
* **Not yet run.** These files were checked here (Caddy's own validator, the Caddyfile serving
  the built dashboard and the API in a browser, the compose file parsed) but not started with
  Docker, which this workspace does not have. The first `up` on the server is the real test.
