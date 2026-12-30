# CLAUDE.md

Instructions for coding agents working in this repository. Setup and the roadmap are in
[README.md](README.md); this file holds what is easy to get wrong.

Last checked against `main` at `05c2f6a` on 29 Dec 2026. If the code disagrees with this file, trust
the code and fix this file in its own pull request.

## What the product must never do

PixelVyne migrates Oracle SQL and PL/SQL to PostgreSQL and shows evidence that the result behaves the
same. **A false success is the worst possible bug.** In every change:

- Do not report an object as migrated because it was converted, deployed or tested superficially. If
  behaviour cannot be established, the object ends in review, refused, missing or needs a human.
- Do not drop a constraint, column, object or dependency silently, and do not invent one.
- Do not guess when a name is ambiguous. Keep it unresolved and stop the object that uses it.
- "No test ran" is not "passed". Every discovered object has exactly one outcome and a reason.
- One bad object blocks what depends on it, not the independent objects in the run.
- PostgreSQL tests passing says nothing about live Oracle. Oracle's side of the tests is recorded or
  written by hand, so never describe a green suite as proof of Oracle equivalence.

## How a run works

`api/runs.py` → `orchestration/migration_runs.py` (freezes the inputs, queues a Celery job) →
`live_engine.run_configured_engine` (picks the engine from `PV_ENGINE`) →
`PipelineEngine.run_migration` in `orchestration/pipeline.py`. All paths are under `backend/app/`.

1. **Analyse**, with no database: `parsers/` builds objects and dependencies, `migration/features.py`
   decides how each can be converted, `orchestration/readiness.py` reports what must stop.
2. **Check the target**: `migration/prepared_target.py` compares the prepared tables and sequences
   with the uploaded Oracle DDL. A mismatch makes the whole run `not_run`. `schema/ddl.py` can plan
   tables from Oracle DDL, but nothing executes that plan yet.
3. **Convert, deploy, test, repair**, in dependency order: `migration/converter.py` (rules first,
   Gemini only if enabled), `migration/postgres_deployer.py`, `validation/`, and
   `orchestration/repair_loop.py`.
4. **Report**: `orchestration/run_result.py` assembles a `MigrationRun`, `reporting/` renders it. An
   expert's fix for a ticket is checked by `orchestration/human_fix.py`.

Facts that span several files:

- `contracts/` (Pydantic) is the seam between the platform, the engine and the frontend. Build and
  split object ids only with `contracts/object_ids.py`. The rules are in
  [contracts/README.md](contracts/README.md).
- The `demo` engine runs the real pipeline on a throwaway target, with recorded Oracle answers and
  Gemini off. The `live` engine executes the original code on Oracle.
- Converted code is untrusted. It is deployed as `pv_deployer` and run as `pv_runner`, never as a
  superuser. Do not widen either role.
- `services/llm_service.py` is the only code that calls Gemini.
- The run or fix row is the truth and its job row only mirrors it. See
  [docs/run-and-job-lifecycle.md](docs/run-and-job-lifecycle.md).
- Logs carry an exception's type or `safe_errors.describe(exc)`, never its message, which can hold
  credentials.

## Commands

Backend, from `backend/`, with Python 3.12 or 3.13 and `pip install -r requirements.txt ruff==0.16.9`:

```bash
export PV_ENV=development
# Full suite. The URL must be a superuser on a throwaway PostgreSQL 16 (port 5440 is an example).
PV_REQUIRE_DB=1 PV_TEST_ADMIN_URL=postgresql://pvci:pvci@localhost:5440/postgres \
  python -m pytest -q -p no:cacheprovider
# Offline suite: a dead address, so database tests skip.
PV_TEST_ADMIN_URL=postgresql://offline:offline@127.0.0.1:1/none python -m pytest -q -p no:cacheprovider
# One file, or one test (set PV_TEST_ADMIN_URL here too).
python -m pytest -q tests/test_object_ids.py
python -m pytest -q -k test_the_real_engine_runs_the_uploaded_sample_through_the_api
ruff check . ../scripts --config ruff.toml
```

Frontend, from `frontend/`, with Node 22 and `npm ci`:

```bash
npx tsc -b && npm run lint && npm test && npm run build
npx vitest run src/test/login.test.tsx     # one file
```

CI runs all of this, plus `git diff --check`, gitleaks, pip-audit and npm audit. It does not run the
browser tests in [e2e/](e2e/README.md). Do not run `ruff format`: it would rewrite most of the backend.

## Testing traps

- **Always set `PV_TEST_ADMIN_URL`.** Unset, it defaults to `localhost:5433`, the Compose `target-db`.
  The tests would create databases there and reset the `pv_deployer` and `pv_runner` passwords.
- **Set `PV_REQUIRE_DB=1`** for any result you report. Without it, database tests skip when PostgreSQL
  is unreachable and the suite still looks green. The README's `docker compose run --rm api pytest`
  has this problem, because nothing listens on port 5433 inside that container.
- Run one full suite at a time per PostgreSQL server. The roles are shared by the whole server.
- One skip is expected: "sample 2" in `test_routes_use_uploaded_names_h1.py` is not in the repository.
- `backend/tests/fixtures/migration_run_sample.json` is also imported by the frontend tests, so run
  both suites when it changes. Regenerate it with `scripts/build_run_fixture.py`, never by hand.
- A regression test must fail on the old code. Run it there and say so.
- `parsers/oracle_parser.py` and `migration/features.py` affect every object. After any edit, run the
  full suite, and check that the sample in `samples/oracle/` still routes the same way.

## Databases, Docker and outside services

- Use throwaway local databases only. Never test or migrate against a shared, production or existing
  project database.
- **Starting the stack never migrates the database.** Migrating is an explicit step, for a new database
  too: `docker compose run --rm api alembic upgrade head`, or `deploy/upgrade.sh` on the hosted stack.
  Stop the API and worker first; the steps are in the README under "Database changes (Alembic)".
- Until the database is at the revision the code expects, the API answers 503, the worker does not start,
  and queued tasks wait. `/api/v1/health/ready` says why. The check is `backend/app/database/revision.py`.
  Do not bypass it or put a migration back into a start command.
- A migrated database is refused by code that lacks the revision. To try a branch that adds one, use a
  separate Compose project with its own volume. Do not run `alembic downgrade` on data anyone needs.
- **A branch without #54 still migrates the database when it starts.** #49 to #53, and the branches built on
  them, are such branches and add revision 0006. Never start one on a database anyone needs. To check, look
  for `alembic upgrade head` in a start command in `docker-compose.yml` or `deploy/api.Dockerfile`.
- Existing PixelVyne containers, images, volumes, databases, backups and build cache are protected, as
  is every other project on the machine. Do not run `docker compose down -v`, any `prune`, or a
  delete. `scripts/smoke_compose.sh` and `.ps1` use their own `pvsmoke` project.
- Do not start, stop or restart the PixelVyne stack or Docker Desktop just to investigate something, and
  do not assume the stack is running. Read-only inspection is fine.
- Do not call live Oracle or Gemini without approval for that specific use.

## Ask before changing

The owner of the project is the owner of this repository. The owner's engineering reviewer makes the
engineering decisions within the owner's authority, and the owner passes them on. Decide routine
implementation details yourself. Every pull request gets an independent review of its exact head commit,
and a later commit is reviewed again. Then one of two rules applies:

- **Fast: go ahead, and report in one summary per batch.** Tests, documentation, stricter refusals, and
  small fixes with a regression test that fails on the old code. The review must have no open findings, and
  the change must not add a migration, weaken a safety guarantee or make the product accept more.
- **Normal: get a decision first.** Migrations, backup and restore, security and roles, anything that lets
  more objects or inputs pass, areas where a false pass, data loss or a wrong conversion was found, and
  changes with open findings or uncertain dependencies. Also contracts, API behaviour, statuses, schema
  identity, migration semantics and architecture.

Treat a change to `contracts/`, `reporting/migration_report.py`, `samples/oracle/`, recorded answers,
`KNOWN_NON_PASSES`, `backend/alembic/versions/`, Compose files, `deploy/` or the CI workflow as normal.

These need the owner's explicit approval every time, on the fast rule too, and an earlier approval does not
carry over: merging, deploying, using or changing a shared, production or existing database, running a real
migration, live Oracle or Gemini, changing credentials or repository access or visibility, deleting Docker
resources or data, and rewriting git history.

## Working alongside other agents

Several people and agents share this repository, and sometimes the same machine:

- The second contributor's agents own #49 to #53, migration 0007, and that contributor's parser and test
  pull requests built on #53.
- The owner's agents own D1, D2 and D3 below, backup and restore, and this file. Work that needs schema
  maps starts from the reviewed head of #53, `233623f`.

Rules for both:

- Before starting, check the branch, `git status`, `HEAD` and the open pull requests.
- One task, one branch, one draft pull request. Never push to `main` or to a branch you do not own.
- Uncommitted changes you did not make belong to someone else. Do not reset, clean, stash or
  overwrite them. If two tasks need the same files, stop and report it.
- A new defect found along the way becomes a separate task, not part of the current change.
- Keep commit messages and pull requests about the change. Do not add AI attribution, co-author or
  "generated by" lines, or agent names in branch names.
- Commit with the git identity of the person you work for, the owner or the second contributor. Inspect the
  configured name and email first. If they are wrong, set the ones that person confirmed for this repository
  only, never globally. If you do not know them, ask. Leave existing commits as they are.

When you report work, give the base and head SHAs, the changed files, the exact commands with passed,
failed and skipped counts, CI status, known limitations and anything uncommitted. Say for each claim
whether you verified it, someone reported it, you inferred it, or it was not checked.

## Not merged yet: schema maps (#49 to #53)

`main` handles one Oracle schema per upload. Mapping several schemas exists only in draft pull requests
#49 to #53, which build on each other. Read them, but do not push to them unless you own them.
**Do not merge them, or run them on an existing database, before migration 0007 is reviewed and included.**
They change the parser, routing, planner and pipeline heavily, so agree on a base with the owner before
touching those areas. Their rules are in `docs/schema-map.md` on `feat/schema-map-corrections`:

- An unmapped schema never falls back to `public`, and the same name in two schemas is two objects.
- Each run keeps its own snapshot of the map. Editing a project's map never changes an existing run.
- Synonyms are not followed. Quoted mixed-case names and schema/package clashes are never guessed.

Delete this section when they merge, and document the merged behaviour above.

## Known defects, not fixed

These are the main ones on `main`; open pull requests list more. Do not rely on these cases working, and
do not fix one inside an unrelated change. Each needs its own approved task and pull request.

- **D1, lost keys.** The DDL reader (`migration/prepared_target.py`) loses unnamed table-level primary,
  unique and foreign keys, and keys added with `ALTER TABLE`. A target that lacks them can be reported as
  matching.
- **D2, mixed files.** The DDL reader finds no tables in a file that also contains PL/SQL.
- **D3, foreign keys to an unmapped schema.** One table with such a key makes the whole run `not_run`,
  instead of stopping only that table and what depends on it. On `main` this applies to a key into any
  other schema. On #53 it applies to schemas that are not in the map.
- Columns `"Name"` and `"NAME"` are merged into one.
- The parser does not find `CREATE FORCE VIEW` or global temporary tables.
