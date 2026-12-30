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
  off the server too. Files ending in `.partial` come from a backup that was killed: incomplete, delete them.
* Restore: `deploy/restore.sh <file>`. **Read "Restoring a backup" below first: it is not cleared for a real server yet.**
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

## Restoring a backup

> **Under review, not for a real server yet.** `restore.sh`, `upgrade.sh`, `backup.sh` and `maintenance-lock.sh` come from
> a prototype (v7). They were tested on throwaway databases and containers only, never on a real server or with a real old
> backup. "Not tested yet" at the end of this section lists what is missing.

`deploy/restore.sh FILE` puts the backup into a new database, migrates and checks it there while the site runs on, then
closes the site, swaps the two databases in one step and checks the result before anyone can write to it. If a check fails, it
goes back by itself. The replaced database is always kept.

| Command | When |
| --- | --- |
| `deploy/restore.sh FILE` | restore a backup |
| `deploy/restore.sh --resume` | after an interruption, or whenever a script says that a restore is not finished |
| `deploy/restore.sh --undo` | go back to the database that the last restore replaced; newer work stays behind in a kept database |

**One server only.** The lock lets one restore, upgrade or backup run at a time, **on this server and for this Compose
project only**. It does **not** stop another server, a `docker` or `psql` command typed by hand, or another tool. During a
restore, run none of those against this stack. Never delete or move the lock file in `/run/lock`. A script notices a deleted
one only if it may see the other script's processes, so run all of them as the same user, or as root.

**The database refuses every network client while it is checked**: the application, admin tools and monitoring, on
every database of that PostgreSQL server. Only `psql` inside the database container works. The test target is another server and is not
affected. Nobody is disconnected by force: if a tool stays connected, nothing is swapped and the site reopens.

**Jobs.** After an accepted restore or undo, waiting and interrupted jobs of the replaced database are discarded and counted. Their
runs stay in that database. A run that says "queued" without a job is marked failed after 20 minutes; start it again if it
is needed. After an automatic return every job is kept, but a run that was queued before the closure can be marked failed too.
**Never let another Celery application use a queue with the same name (`celery`, Celery's default) in this Redis database:** its jobs cannot be told
apart from the platform's and would be discarded. Jobs in other queues, and entries that cannot be read, are left alone.

**What a restore does not carry over.** Settings made with `ALTER DATABASE ... SET` or `ALTER ROLE ... IN DATABASE` are **listed, not
copied**: set them again by hand. The access rights of the database itself are copied from the live database, not from the backup.

**What the checks cover.** The new API starts, finds the right revision and answers ready; the new worker answers a ping; a temporary
account that can only read, `pv_restore_check`, is refused every write. Signing in is not covered, because it writes. After the database is opened,
the script checks that the API can write and that the real worker answers. If a script stops because that account exists, look at it
with `\du+ pv_restore_check` before you remove it.

**What cannot be detected.** An unfinished restore is recorded in four places: a table, the rules in `pg_hba.conf`, a copy of that file
and the comment of the database. If some are lost, the scripts notice and keep the site closed. If somebody removes **all four**, or
removes them and writes matching ones, no script can know that a restore was unfinished.

### Unclear restore state

`--resume` stops with this message when it cannot know what is safe: the records disagree, or `pg_hba.conf` is damaged and its
copy is not whole. The site is closed and every database is kept. **Do not repair it in place:** do not edit `pg_hba.conf` or
the table `pv_restore`, and do not delete a file, a database or a volume. Copy the databases out and restore the right one on a new server.
The old server stays as it is until the new one is proven.

**Before you start**, all of these must be true. If one is not, stop and get help.

* `--resume` was run once more and stopped with the same message.
* No script is running: `flock -n /run/lock/pixelvyne-prod-maintenance.lock true && echo free` prints `free`.
* The disk has room for a copy of every database: compare `docker system df -v` with `df -h .`

1. Stop the stack, and start only its database, without a network and with rules of its own. Nothing in the volume is edited.
   <!-- recovery: start -->
   ```bash
   C="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod"
   $C stop -t 960 worker
   $C stop web api app-db
   $C run -d --no-deps --name pv-rescue -u postgres --entrypoint bash app-db -c \
     'echo "local all pixelvyne trust" > /tmp/hba; exec postgres -c hba_file=/tmp/hba -c listen_addresses='
   sleep 10; docker exec pv-rescue pg_isready -U pixelvyne
   ```
   It must say `accepting connections`. **If not, stop:** `docker logs pv-rescue`, and get help.
2. List the databases. A closed one (`f`) must be opened to be copied; that changes nothing in it.
   <!-- recovery: list -->
   ```bash
   R="docker exec -i pv-rescue"
   $R psql -U pixelvyne -d postgres -c "SELECT datname, datallowconn, shobj_description(oid, 'pg_database') FROM pg_database WHERE datname LIKE 'pixelvyne%'"
   NAMES=$($R psql -U pixelvyne -d postgres -XAtc "SELECT datname FROM pg_database WHERE datname LIKE 'pixelvyne%'")
   for d in $NAMES; do $R psql -U pixelvyne -d postgres -c "ALTER DATABASE $d ALLOW_CONNECTIONS true"; done
   ```
3. Copy **every** one of them out, read each copy back, and note what is in it.
   <!-- recovery: copy -->
   ```bash
   (umask 077; mkdir -p deploy/backups; for d in $NAMES; do
     $R pg_dump -U pixelvyne -d $d --format=custom > deploy/backups/rescue-$d.dump \
       && $R pg_restore -f /dev/null < deploy/backups/rescue-$d.dump && echo "$d: copy is whole" || echo "$d: COPY FAILED"
     $R psql -U pixelvyne -d $d -c "SELECT (SELECT version_num FROM alembic_version) AS revision, (SELECT count(*) FROM projects) AS projects,
       (SELECT count(*) FROM migration_runs) AS runs, (SELECT count(*) FROM users) AS users, (SELECT max(at) FROM audit_events) AS last_event"
   done)
   ```
   **If a copy failed, stop:** keep the server as it is and get help.
4. Stop the temporary server: `docker stop pv-rescue && docker rm pv-rescue`. Leave the stack stopped and its volumes alone.
5. Decide which database is the right one, from the notes and the last event. `unfinished restored` is the backup that was being restored; the one
   named `previous=` in it was live before. **If you cannot tell, or two of them hold work that is needed, stop and get help.** They cannot be merged.
6. On a **new** server, do "First install" with the same commit of the code, then `deploy/restore.sh rescue-NAME.dump`.

**It worked only if** `restore.sh` ended without an error, step 3's numbers are the same in the new database (a migration may add to
the revision), an admin can sign in, and a test run finishes. Only then point the DNS name at the new server. Then read "Missing access rights": a new
server starts with PostgreSQL's default rights for the database, so take away again what an administrator had taken away; and a copy of the database that was
being checked brings its narrower rights with it. Keep the old server and the copies until the owner says otherwise.

### Missing access rights

While a restore is checked, the group `PUBLIC` (every database account) loses the right to create temporary tables and large objects in that database, and gets
it back afterwards. If the record of the restore was lost, the note of what it had is lost with it, and the rights can **stay narrower**. That is
on purpose: the scripts never hand out a right they are not sure about. PixelVyne itself is not affected, because its account is a superuser. Another account or tool
that uses this database could fail with "permission denied". Each restore, `--resume` and `--undo` says at its end which of these rights are missing.

**Before you give one back:** no restore is unfinished (`--resume` ends without an error), and the person who administers the database confirms that nobody took the
right away on purpose. **If nobody can confirm it, stop and leave it as it is.** Look first and keep the answer:

<!-- rights: look -->
```bash
P="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod exec -T app-db psql -U pixelvyne -d pixelvyne"
$P -c "SELECT has_database_privilege('public', 'pixelvyne', 'TEMPORARY') AS temporary, has_function_privilege('public', 'lo_creat(integer)', 'EXECUTE') AS lo_creat, has_function_privilege('public', 'lo_create(oid)', 'EXECUTE') AS lo_create, has_function_privilege('public', 'lo_from_bytea(oid,bytea)', 'EXECUTE') AS lo_from_bytea"
```

Then give back only what the script named and was confirmed. With all four confirmed that is:

<!-- rights: give -->
```bash
$P -v ON_ERROR_STOP=1 -1 -c "GRANT TEMPORARY ON DATABASE pixelvyne TO PUBLIC" \
  -c "GRANT EXECUTE ON FUNCTION lo_creat(integer), lo_create(oid), lo_from_bytea(oid, bytea) TO PUBLIC"
```

**Afterwards** the first command must show `t` for exactly the rights that were given back, and the others unchanged.

### Not tested yet

The evidence is 104 cases on throwaway containers with recorded or invented data, and the tests in `backend/tests/test_restore_scripts.py`. It is not
production validation. Still missing before a real server: the complete stack with the real web server (Caddy, HTTPS) instead of a stand-in,
with sign-ins, a worker restart, queue recovery, access rights and failed upgrades and restores; a real server; a real
old backup; a backup over 200 MB; the live engine's worker; IPv6 with these final scripts.

## Live Oracle runs (PV_ENGINE=live)

The worker can run the real pipeline instead of the demo: `PV_ENGINE=live` in `deploy/env.prod`
(the same pipeline as `scripts/migrate.py`). Before turning it on:

* **Non-production Oracle only.** During tests the original procedures, functions and triggers run
  on Oracle. Each call is rolled back, but sequence draws, autonomous transactions and anything the
  code does outside the database are not. `ORACLE_DSN` must point to a copy of the customer's
  Oracle, never to production. `PV_ORACLE_NON_PRODUCTION=true` is your confirmation of that; live
  runs are refused without it.
* **Prepare the target first.** Create `pv_deployer` and `pv_runner` with
  `scripts/setup_target_roles.py`, and the tables the code needs (until M3 creates them). Set
  `TARGET_DEPLOYER_URL`, `TARGET_RUNNER_URL` and `TARGET_DATABASE_NAME`. If tables are missing,
  the run reports them and deploys nothing.
* **One live run at a time per target database.** A second one is refused at once; start it again
  when the first has finished. The lock is released when a run ends, fails or its worker stops.
* **Time limits.** Oracle: 10 s to connect, 60 s per call (a stuck call fails that test, and the
  object needs a person). PostgreSQL roles: 30 s per statement. A whole run: 15 minutes.
* **Not yet:** fix checks on live runs (refused with an explanation), Gemini (off), creating
  tables or copying data (M3).

## What this stack is not (yet)

* **Development mode.** `PV_ENV=development` runs migrations with the demo engine: the sample
  system, Oracle's recorded answers, Gemini off. That is checkpoint 1. Live Oracle runs are
  described above; Gemini needs its own approval and key.
* **One server.** No high availability; production v1 adds monitoring, tested restores and
  upgrades without downtime (plan, Phase 3).
* **Not yet run.** These files were checked here (Caddy's own validator, the Caddyfile serving
  the built dashboard and the API in a browser, the compose file parsed) but not started with
  Docker, which this workspace does not have. The first `up` on the server is the real test.
