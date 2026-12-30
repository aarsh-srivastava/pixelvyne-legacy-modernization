# Hosting PixelVyne on one server

A hosted stack for checkpoint 1 (the sample through the hosted app, with logins). One Linux VM
with Docker; Caddy in front gets the HTTPS certificate itself. Nothing but ports 80 and 443 is
published. The developer stack (`docker-compose.yml` at the root) is separate and unchanged.

| Container | What it is |
| --- | --- |
| `web` | Caddy: the built dashboard, HTTPS, security headers, `/api` forwarded to `api` |
| `api` | FastAPI (2 workers); answers 503 until the database is at its revision |
| `worker` | Celery: migration runs and fix checks; does not start until the database is at its revision |
| `app-db` | PostgreSQL 16: projects, files, runs, fixes, users, audit (backed up) |
| `target-db` | PostgreSQL 16: each run's throwaway test database (not backed up) |
| `redis` | the job queue (nothing persisted) |

## First install

1. A VM (2 vCPU, 4 GB RAM, 40 GB disk is plenty for the sample) with Docker Engine and the
   compose plugin, and a DNS name pointing at it. Open ports 80 and 443 only.
2. Clone the repository to `/opt/pixelvyne`, then `cp deploy/env.prod.example deploy/env.prod`
   and fill in every value. Generate passwords with `openssl rand -hex 24`; the same
   password goes in `APP_DB_PASSWORD` and in `APP_DATABASE_URL` (likewise for the target).
   `chmod 600 deploy/env.prod`. It is in `.gitignore`: never commit it.
3. Build, set up the platform database, then start. Starting never does the second step for you:
   ```bash
   docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod build
   docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod run --rm api alembic upgrade head
   docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod up -d
   ```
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
* Upgrade: `git pull`, then `deploy/upgrade.sh`. It builds, stops the API and worker (a run in progress
  finishes first, at most 15 minutes), takes a backup, migrates the database, and starts them again: a
  short outage, longer if a run was in progress. If the backup or the migration fails, they stay stopped.
  A run still waiting in the queue is marked failed after 20 minutes, and the stop counts towards that:
  start it again after the upgrade. To stop them by hand: `docker compose ... stop api`,
  then `docker compose ... stop -t 960 worker`.
* If the site answers 503, `docker compose ... logs api worker` shows the database's revision and the
  one the code expects. **Newer than the code:** go back to the code that has that revision. Do not run
  `alembic downgrade`: it can lose data.

## Live Oracle runs (PV_ENGINE=live)

The worker can run the real pipeline instead of the demo: `PV_ENGINE=live` in `deploy/env.prod`
(the same pipeline as `scripts/migrate.py`). Before turning it on:

* **Non-production Oracle only.** During tests the original procedures, functions and triggers run
  on Oracle. Each call is rolled back, but sequence draws, autonomous transactions and anything the
  code does outside the database are not. `ORACLE_DSN` must point to a copy of the customer's
  Oracle, never to production. `PV_ORACLE_NON_PRODUCTION=true` is your confirmation of that; live
  runs are refused without it.
* **Mark the copy.** The schema of `ORACLE_USER` must also hold a table named `PV_DISPOSABLE_COPY`,
  or the run is refused before it runs or deploys anything. `scripts/seed_oracle.py` creates it for the
  sample. On another copy, create it by hand as that user, after checking that it really is a copy:
  `CREATE TABLE pv_disposable_copy (note VARCHAR2(200))`. Never create it in a production database.
* **Prepare the target first.** Create `pv_deployer` and `pv_runner` with
  `scripts/setup_target_roles.py`, and the tables the code needs (or see the next point). Set
  `TARGET_DEPLOYER_URL`, `TARGET_RUNNER_URL` and `TARGET_DATABASE_NAME`. If tables are missing,
  the run reports them and deploys nothing.
* **Or let the run create the tables** in an empty target database, with the rows of the Oracle copy:
  `PV_TARGET_PREPARATION=migrate`, and `TARGET_SCHEMA_OWNER_URL` for the role that
  `scripts/setup_target_roles.py --schema-owner` creates. The rules are in `docs/oracle-copy.md`.
  Every such run needs a new, empty database.
* **One live run at a time per target database.** A second one is refused at once; start it again
  when the first has finished. The lock is released when a run ends, fails or its worker stops.
* **Time limits.** Oracle: 10 s to connect, 60 s per call (a stuck call fails that test, and the
  object needs a person). PostgreSQL roles: 30 s per statement. A whole run: 15 minutes.
* **Not yet:** fix checks on live runs (refused with an explanation), Gemini (off).

## What this stack is not (yet)

* **Development mode.** `PV_ENV=development` runs migrations with the demo engine: the sample
  system, Oracle's recorded answers, Gemini off. That is checkpoint 1. Live Oracle runs are
  described above; Gemini needs its own approval and key.
* **One server.** No high availability; production v1 adds monitoring, tested restores and
  upgrades without downtime (plan, Phase 3).
* **Not yet run.** These files were checked here (Caddy's own validator, the Caddyfile serving
  the built dashboard and the API in a browser, the compose file parsed) but not started with
  Docker, which this workspace does not have. The first `up` on the server is the real test.
