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
