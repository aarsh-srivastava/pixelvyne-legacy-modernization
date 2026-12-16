# Schema maps

A project's **schema map** says which PostgreSQL schema each Oracle schema becomes. It is the first
part of the schema-aware migration milestone; translation, routing and target planning build on it.

## The map

```json
{"legacy": "public", "hr": "hr_target"}
```

* Kept with the project (`projects.schema_map`, with `projects.schema_map_version`). A new project
  starts with the **upload schema to `public`**: `{"legacy": "public"}`, or the schema `ORACLE_USER`
  names. The upload schema is the schema of every unqualified name in the uploaded files.
* **Every run takes a snapshot** (`migration_runs.schema_map`) when it is created, and uses only that.
  A map changed later never changes a run that is already queued, running or finished. Runs created
  before schema maps existed have no snapshot (`null`) and used the upload schema to `public`.
* An Oracle schema that is **not in the map is never given a default**: its objects go to REVIEW.

## Rules (`app/schema/schema_map.py`)

| Rule | Why |
|---|---|
| Oracle names are normalised as object ids are: quotes removed, lower case (`LEGACY` = `legacy` = `"Legacy"`). Two spellings of one schema in a map are refused. | The map and every object id must agree. PixelVyne does not tell apart Oracle schemas that differ only by quoted case (a known limitation). |
| PostgreSQL names must pass `check_target_schema`: plain lower-case identifiers, not reserved, not `pg_*` or `information_schema`, at most 63 characters. | They are written unquoted into generated SQL. Nothing is quoted or escaped: an unsafe name is refused. |
| Two Oracle schemas may not share a PostgreSQL schema. | Their objects could collide by name. |
| The upload schema must be in the map and map to `public`. | The deployer and the test runner create and run every object in `public`; another target comes with restricted deployment (M3a part 2). |
| At most 50 entries. | |

Every problem is reported at once.

## Translation and routing (part B)

A run, and every fix check of it, is analysed, translated and routed with the run's snapshot
(`app/schema/active.py`: `execute_run` and `execute_fix` set it; outside a run the default map applies).
A snapshot that no longer validates (for example, `ORACLE_USER` changed since the run was queued)
fails the run before anything runs: "The run's schema map cannot be used: ...".

**What the rules write** (with `{"legacy": "public", "hr": "hr_target"}`):

| Oracle | PostgreSQL |
|---|---|
| `legacy.emp_seq.NEXTVAL`, `HR.EMP_SEQ.CURRVAL` | `NEXTVAL('public.emp_seq')`, `CURRVAL('hr_target.emp_seq')` |
| `"Legacy"."EmpSeq".NEXTVAL` | `NEXTVAL('public."EmpSeq"')`: the object's quoted case is kept (#32) |
| `FROM hr.employees e JOIN legacy.depts d`, `INSERT INTO hr.employees`, `UPDATE`, `DELETE` | `hr_target.employees`, `public.depts` |
| `"SALARY"`, `"USER"`, `"Mixed"` | `salary`, `"user"` (reserved), `"Mixed"`: Oracle's case rule |
| `v hr.employees.salary%TYPE`, `p IN hr.employees.emp_id%TYPE`, `r legacy.audit_log%ROWTYPE` | `hr_target.employees.salary%TYPE`, ..., `public.audit_log%ROWTYPE` |
| `legacy.calc(1)`, `legacy.payroll_pkg.net_pay(1)` | `calc(1)`, `payroll_pkg.net_pay(1)` (members live in the package's schema, D1) |

The same mapping applies inside PL/SQL bodies (`SELECT ... INTO`, assignments, cursor `FOR` loops, DML),
views, and CONNECT BY (R14). An unqualified name is left as written.

**What is never converted:**

| Case | Where it stops |
|---|---|
| A reference to a schema that is **not in the map** (`finance.ledger`), in SQL, PL/SQL or an anchored type | The translator reports it, so no rule writes it. An object that uses such an uploaded object, or lives in such a schema, goes to REVIEW (`OUTSIDE_SCHEMA_MAP`). Gemini never sees it. |
| A reference to another schema that **no uploaded file defines** (mapped or not) | Readiness stops it, as before (`EXTERNAL_REFERENCE`). The message now says what the map does with that schema: "the schema map sends hr to hr_target, but no uploaded file defines this object", or "schema finance is not in the project's schema map, so nothing says where it goes in PostgreSQL". |
| A routine, view or trigger **outside the upload schema**, or a call to one (`hr.calc()`) | REVIEW: only the upload schema's routines are deployed (`pv_deployer` works in `public`). |
| An object Gemini would convert that uses objects in **another schema** | REVIEW: the approved Gemini prompt does not apply the map, so only the rules may convert it. |
| A three-part name (`db.hr.employees`) | Reported (database link or catalog). |

## Multi-schema uploads (part C)

One upload may hold several Oracle schemas (Aarsh's decision, 16 Dec):

* **Ownership.** Every object keeps the schema its `CREATE` names (`CREATE TABLE hr.employees` is
  `table:hr.employees`); an unqualified `CREATE` belongs to the upload schema, as before.
* **Identity.** The same name in two schemas is two objects (`hr.employees`, `finance.employees`,
  `legacy.employees`). The same object twice in one schema is still a duplicate. Two spellings that
  fold to one schema (`HR` and `"Hr"`, or `"legacy"` next to the upload schema `LEGACY`), or a schema
  name that cannot be an object id, refuse the upload ("Schemas PixelVyne cannot tell apart") rather
  than mixing their objects up.
* **Resolution.** As Oracle resolves stored code: an unqualified name in the object's own schema
  (`employees` in an HR function is `hr.employees`); `schema.name` in that schema. A name is never
  looked up in another schema by itself, and another schema's routine or package is never callable
  by its bare name. A reference to an uploaded schema that matches no object is *missing* (a file is
  probably missing: it stops the object); a reference to a schema not in the upload stays *external*.
* **Column types** are kept per schema (`hr.employees.salary` and `finance.employees.salary` never
  overwrite each other); an unqualified `table.column` means the upload schema's table.
* **Readiness.** Tables and sequences of a schema the map leaves out get a REVIEW finding
  (`OUTSIDE_SCHEMA_MAP`), as does every routine using them.
* **Prepared target.** Each table and sequence is checked in the PostgreSQL schema its Oracle schema
  maps to (`hr.employees` in `hr_target`), never in `public` by its name; one of an unmapped schema is
  `missing` without looking ("Oracle schema finance is not in the project's schema map, so it has no
  PostgreSQL schema to be checked in"). The pre-flight also requires each mapped schema to exist and
  `pv_deployer` and `pv_runner` to have `USAGE` on it, plus the usual table and sequence rights
  (`CREATE` only on `public`, where the routines are deployed).

Not yet (later parts):

* Routines, views and triggers outside the upload schema are not deployed (REVIEW).
* Generated tests seed only the upload schema's tables, so a routine reading `hr_target` tables has no
  generated test data yet. Real runs need Oracle, which is not authorised here.
* M3a planning (`app/schema/ddl.py`) still plans one target schema; cross-schema planning is next.

## API

| | |
|---|---|
| `GET /api/v1/projects/{id}/schema-map` | `{"schema_map": {...}, "version": 3, "upload_schema": "legacy"}`. Viewers may read it. |
| `PUT /api/v1/projects/{id}/schema-map` | Body `{"schema_map": {...}, "version": 3}`, the version that was read. Engineers only. 422 lists every problem; **409** if the map changed since that version (one conditional UPDATE, so of two concurrent changes exactly one wins). Each change is audited (`schema_map_changed`, with the map before and after). |
| `POST /api/v1/projects/{id}/runs` | Checks the stored map again: 422 if it cannot be used (for example, changed outside the API). |
| `GET /api/v1/runs/{id}` | Includes the run's `schema_map` snapshot (`null` for runs from before schema maps). |

## Database migration `0006`

Additive and backward compatible:

* `projects.schema_map` JSONB NOT NULL; existing projects are given the default map.
* `projects.schema_map_version` INTEGER NOT NULL DEFAULT 1.
* `migration_runs.schema_map` JSONB NULL; existing runs keep NULL.

`alembic downgrade 0005` drops the three columns (non-default maps are lost; nothing else changes).
The migration runs where `alembic upgrade head` runs (the api container on start). It has not been run
against any shared or production database.
