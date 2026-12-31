# PixelVyne Modernize

Agentic Oracle → PostgreSQL migration that proves the migrated code still behaves the
same. Upload legacy SQL, and the platform discovers objects and dependencies, converts
them (SQLGlot → Gemini, with deterministic conversion rules), runs every object on **both** databases with the
same tests, loops failures back for repair, and reports the evidence.

Translation is a commodity; **verified functional equivalence is the product.**

## Roadmap

Status on 11 Dec 2026. "Done" means merged into `main`; "In review" means a draft pull request that is not merged yet.

**Built and working end to end (on the sample Oracle system, with recorded Oracle answers):**

| Step | What | Status |
| --- | --- | --- |
| 1–7 | Prerequisites, repository, contracts, Docker Compose, platform database, Celery jobs, sample system with planted traps | Done |
| 8 | Ingestion, parsing, dependency order, feature detection, input safety (duplicates, missing references, allow-list, empty files, a size limit for a whole upload) | Done |
| 9 | Conversion: SQL and PL/SQL rules (including reserved column names and one shape of `CONNECT BY`), Gemini fallback (off unless a key is set), least-privilege deployer; `CHAR` padding sent to review | Done |
| 10 | Validation: Oracle-vs-PostgreSQL harness, golden tests, recorded edge cases, generated tests for any object (M2), a strict comparator (types, time zones, application errors) | Done |
| 11 | Repair loop, readiness report, repair tickets, human fixes checked against Oracle's recorded cases; says so when no test ran | Done |
| 12 | One pipeline entry point (M1), API and worker, migration report, web app with sign-in, roles, mobile layout and breadcrumbs; a portable browser test suite (`e2e/`) | Done |

**In review:**

* Evidence coverage: the report shows how many deployed objects were tested, and never labels an untested object "Equivalent".
* Live engine: the worker can run the live engine (`PV_ENGINE=live`) against a non-production copy of Oracle and a prepared target, one live run at a time. A real Oracle run is not approved yet.

**Next (planned, not built):**

| Milestone | What | Needs |
| --- | --- | --- |
| Live check | One opt-in run of the live engine against a non-production Oracle copy | The live engine approved; coordinated with the repository owner |
| M3 | Tables and sequences created from Oracle DDL, data copied, row counts and checksums matched; later, reading directly from a live Oracle database | Design decisions D1–D11; live Oracle for the data copy |
| Pilot | A first real Oracle system, with live Oracle and Gemini runs | Approval, a pilot system, hosting |
| Wider corpus | A larger, realistic sample beyond the 7-file system | After M3 |
| Acceptance | One end-to-end run on the pilot system, accepted | All of the above |

Until M3, the target tables are prepared separately (`samples/postgres/01_schema.sql`), and runs convert and test the code objects: functions, procedures, views and triggers.

## Quick start

Prerequisites: Docker Desktop (give it ≥ 6 GB RAM; Oracle needs about 2 GB),
Python 3.12, Git.

```bash
cp .env.example .env                 # then paste your GEMINI_API_KEY into .env
docker compose build
docker compose run --rm api alembic upgrade head   # set up the platform database (an explicit step)
docker compose up -d                 # first Oracle start takes a few minutes
docker compose ps                    # wait until oracle shows (healthy)
```

Starting the stack never migrates the database. PostgreSQL creates the empty database, the
`alembic upgrade head` command above creates or updates its tables, and only then do the `api` and
`worker` work. If the database is not at the revision the code expects, the `api` answers 503
(`/api/v1/health/ready` says why) and the `worker` does not start.
API docs: <http://localhost:8000/docs>

The ports (5432, 5433, 1521, 6379, 8000) are published on `127.0.0.1` only: this machine's
browser, DB tools and scripts reach them, other devices on the network do not, because the
passwords are public development defaults. To reach them from a VM or another machine on a
trusted network, start the stack with `PV_BIND_ADDRESS=0.0.0.0` set in the shell.
If one of those ports is already taken on your machine (another local PostgreSQL, say), set
`PV_APP_DB_PORT`, `PV_TARGET_DB_PORT`, `PV_ORACLE_PORT`, `PV_REDIS_PORT` or `PV_API_PORT`; the
scripts and the dashboard's proxy (`PV_API_URL`) then need the same ports.
The `api` and `worker` wait for their databases and Redis to be healthy and restart if they stop;
the worker does not wait for Oracle (the demo engine never uses it), so the demo works before
Oracle has finished its first start. Live runs (`PV_ENGINE=live`) need Oracle: start them only once
`docker compose ps` shows oracle as healthy, or they fail when they first try to reach it.

Then, from your laptop:

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install oracledb "psycopg[binary]" redis

# The scripts that run code on Oracle refuse unless you confirm it is a non-production copy
# (the local Oracle container is one). Windows PowerShell: $env:PV_ORACLE_NON_PRODUCTION="true"
export PV_ORACLE_NON_PRODUCTION=true

python scripts/check_env.py      # Oracle OUT-param call, both Postgres DBs, Redis, '' vs NULL demo
python scripts/seed_oracle.py    # load (or reset) the sample legacy system into Oracle
python scripts/smoke_api.py      # health -> project -> ZIP upload -> files -> Celery job
```

All three should end in PASS. Unit tests run inside the container:

```bash
docker compose run --rm api pytest -q
```

## Layout

```
backend/
  app/
    main.py              FastAPI app, CORS, /api/v1/health (liveness) and /health/ready (readiness)
    config.py            settings from env (.env via docker-compose)
    worker.py            Celery app
    api/                 REST routes + response schemas
    contracts/           Pydantic models + interfaces between pipeline stages
    database/            SQLAlchemy models, session
    ingestion/           safe extraction of uploaded SQL / ZIP
    orchestration/       Celery tasks, job tracking, (next) LangGraph graph
    services/            llm_service.py: the only code that calls Gemini
    migration/           IR, SQLGlot conversion and gated Gemini fallback
    validation/          (next) execution harness, comparator, test generation
    reporting/           (next) migration report
  alembic/               migrations (0001: projects, source_files, jobs)
  tests/
samples/oracle/          the "legacy" system + EXPECTED.md (golden answers)
scripts/                 check_env.py, seed_oracle.py, smoke_api.py
contracts/               exported JSON schemas
frontend/                (step 11) React + Vite
```

## Database changes (Alembic)

```bash
docker compose run --rm api alembic revision --autogenerate -m "add ir_objects"
# read the new file in backend/alembic/versions/ before committing
docker compose run --rm api alembic upgrade head
docker compose run --rm api alembic heads     # must print exactly one head
```

After a pull or a branch switch that brings a new revision, stop the API and worker, migrate, and
start them again. The worker first finishes the run in progress, at most 15 minutes
(`docker compose stop -t 0 worker` gives that run up):

```bash
docker compose stop api
docker compose stop -t 960 worker
docker compose run --rm api alembic upgrade head
docker compose up -d
```

* One migration runs at a time. It waits up to `MIGRATION_LOCK_TIMEOUT_SECONDS` (default 10) for
  another migration or a table in use, then gives up and changes nothing.
* A migrated database does not work with a branch that lacks the revision: that branch's API and
  worker refuse it. To try a branch with a new revision and keep your data where it is, give it its own
  project name and ports (`docker compose -p pvtry ...`, `PV_API_PORT` and the others above): it then
  has its own database volume.
* Do not go back with `alembic downgrade` on data you need: it drops what the revision added.

If two branches both added a revision, `alembic heads` shows two: run
`alembic merge heads -m "merge"` and commit the merge file.

## Working rules

1. Pull before you start, push before you stop. Small commits with clear messages
   (`feat(validation): oracle execution harness`).
2. Work on short-lived branches and merge through a PR, even between the two of you,
   so `main` always runs.
3. Never commit `.env` or API keys. Only synthetic sample code goes to Gemini.
4. Generated code only ever runs in `target-db`, never in `app-db`.
5. `samples/oracle/EXPECTED.md` is the answer key. If a real Oracle run disagrees
   with it, Oracle wins: fix the file.
