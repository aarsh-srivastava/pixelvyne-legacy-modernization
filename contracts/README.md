Exported JSON schemas of backend/app/contracts (see export_schemas.py).

# Canonical object identity (contract 0.2)

Agreed by Aarsh and Tarun on 10 Nov 2026. Implemented once, in
`backend/app/contracts/object_ids.py`; every stage imports it from `app.contracts`.
No component formats or splits object_ids by hand.

## Format

| Object | object_id |
| --- | --- |
| Table, view, sequence | `table:legacy.employees` |
| Standalone function, procedure, trigger | `procedure:legacy.calc_bonus` |
| Package (spec + body) | `package:legacy.payroll_pkg` |
| Package member | `function:legacy.payroll_pkg.net_pay` |
| Overloaded member | `procedure:hr.pkg.calculate(number,date)` |
| Reference not in the upload | `unresolved:legacy.bonus_rules`, `unresolved:pkg.fn` |

Two parts after the kind are `schema.object`; three are `schema.package.member`.
The object_id is the **source identity**. It is not the PostgreSQL name: the converter
chooses target names.

## Rules

1. **Lower-case, schema always present.** `normalize_identifier()` removes quotes and
   lower-cases. Unqualified source names get `default_schema(settings.ORACLE_USER)`,
   which falls back to `legacy`. The contracts layer never reads settings itself.
2. **Overloads.** The parser/analyzer decides that a name is overloaded and passes
   `signature=[raw types]`. `make_object_id()` never guesses. Types are lower-case,
   size and precision removed, in declaration order (`VARCHAR2(20)` -> `varchar2`).
   `signature=[]` gives `()` for a zero-argument overload.
3. **Collisions.** `"Emp"` and `EMP` both normalize to `emp`. Only the full set of
   discovered objects can reveal that, so the parser calls
   `check_unique_object_ids()`, which raises `ObjectIdCollisionError`. Distinct source
   objects are never merged silently.
4. **Unresolved references are kept, never guessed.** `make_unresolved_id()` adds the
   default schema to a 1-part reference only. `pkg.fn` stays `unresolved:pkg.fn`
   because it could be `schema.object` or `package.member`. The planner turns each into
   a `missing_dependency` blocker.
5. **Package constants and variables are not objects.** `payroll_pkg.c_allowance`
   makes the referencing object depend on `package:legacy.payroll_pkg`.
6. **No separate schema field.** `parse_object_id(obj.object_id).schema` gives it.

## Fields that hold identities

| Field | Holds |
| --- | --- |
| `IRObject.object_id` | the object's own canonical id |
| `IRObject.depends_on` | canonical ids of prerequisites, including `unresolved:` |
| `IRObject.reads_tables`, `writes_tables` | bare lower-case table names (watched by the harness) |
| `IRObject.trigger.table` | canonical id of the table or view a trigger fires on (never `unresolved:`) |
| `TestCase.object_id`, `ConversionResult.object_id`, ... | canonical ids |

## Triggers

`TriggerInfo` says what makes a trigger fire; `writes_tables` says what its body changes.
For `AFTER UPDATE OF base_salary ON employees FOR EACH ROW ... INSERT INTO salary_audit`:

- `trigger.table = "table:legacy.employees"` (also listed in `depends_on`)
- `trigger.timing = "after"`, `trigger.events = ["update"]`
- `trigger.update_columns = ["base_salary"]`, `trigger.for_each_row = True`
- `writes_tables = ["salary_audit"]`. The fired-on table is not a write.

`trigger.table` must be a resolved table or view id. If the fired-on table is not in the
upload, the trigger gets `trigger=None`, the reference stays in `depends_on` as
`unresolved:...`, and the planner raises a `missing_dependency` blocker.

## Tests

- `backend/tests/test_object_ids.py`: the helpers (round trips, overloads, package
  members, unresolved references, invalid ids, normalization, collisions, TriggerInfo).
- `backend/tests/test_object_id_conformance.py`: the parser's output for
  `samples/oracle` meets this contract. Marked `xfail(strict=True)` until PR B.

# Pipeline contracts (contract 0.7)

Proposed by Tarun, for Aarsh's approval, as the Phase 0 contract PR (`contract/v0.7-pipeline`).
The seam between Workstream A (platform) and Workstream B (engine): neither imports the
other's modules, only these contracts.

| Module | Holds |
| --- | --- |
| `pipeline.py` | `SourceFile`, `MigrationOptions`, `TargetEnvironment` (never stored), `ObjectOutcome`, `ObjectStatus`, `Route`, `GeminiCall`, `RunMetrics` (A12–A17), `MigrationRun` |
| `schema_defs.py` | `TableDef`, `ColumnDef`, `ForeignKeyDef`, `SequenceDef`, `ParityCheck`, `SchemaObjectOutcome`, `SchemaMigrationResult` |
| `models.py` | `RepairRun`, `AttemptRecord`, `RepairOutcome`, `FailureCategory` (moved from `orchestration/repair_loop.py`, which re-exports them) |
| `interfaces.py` | `MigrationEngine` (B), `SchemaMigrator`, `SourceProvider`, `ProgressSink`, `ReportWriter` (A) |

## Rules the models enforce

1. **No silent skips (A17).** `MigrationRun.objects` has exactly one outcome per object in
   `MigrationRun.discovered`; a run with a missing, extra or duplicated object does not load.
2. **Every outcome has a status and a reason.** `passed` (deployed, every test of the final
   version passed), `passed_needs_review` (tests passed, sign-off still needed, or no test ran),
   `needs_human`, `not_converted` (deliberately not attempted), `error` (the engine failed
   outside the repair loop; always unexplained, A16). The status of a routine or view is the
   one its `RepairRun` ends in; a table's or sequence's is the one its schema outcome gives. Since 0.9 a
   table or sequence that is ready may end `passed_needs_review` instead of `passed`, never the other way
   round: a statement of the upload that can have changed it was not read, or (0.11) it has known differences.
3. **Routes (A2):** `rules`, `gemini`, `review`, `schema` (tables and sequences only), `none`.
   Only `gemini`-route objects may have Gemini calls or Gemini attempts.
4. **Gemini:** none recorded when `options.gemini` is off; requests (cache hits excluded)
   never exceed `options.gemini_request_budget`, which must be stated when Gemini is on.
5. **Metrics are computed**, never set: `metrics == RunMetrics.of(objects, schema_result, len(discovered))`.
6. **Secrets:** `TargetEnvironment` keeps URLs and passwords as `SecretStr` and is not part of
   any stored model.

## What the version stands for

`CONTRACT_VERSION` stands for the fields **and** for the rules above, since a run that breaks a rule does not
load. A run is read under the rules of the version that wrote it (`READABLE_VERSIONS`), and its stored version
and results are never rewritten. 0.9 reads 0.8 runs. 0.8 code refuses a 0.9 run, and says so.

A run is stored with the version that wrote it, which is never rewritten; `READABLE_VERSIONS` lists the ones this code
still reads. 0.10 adds to `ForeignKeyDef` how the key works (`on_update`, `deferrable`, `initially_deferred`,
`validated`); they are `None` in a 0.8 or 0.9 run, which did not record them. 0.9 code refuses a 0.10 run.

0.11 is for runs that create the tables themselves (`docs/oracle-copy.md`):

- `RunStatus.failed`: creating the tables or copying the rows began and did not finish. Nothing was converted.
  `not_run` stays the word for a run that was refused before it changed anything. A run is `failed` exactly when
  a migrated table or sequence is `failed` or `mismatch`.
- `SchemaObjectStatus.not_run`: refused before it was created. Its object ends `not_converted`.
- `SchemaObjectOutcome.known_differences`: every check passed, and PostgreSQL still behaves differently in a way
  the checks cannot remove. The object ends `passed_needs_review`, never `passed`.

A 0.8, 0.9 or 0.10 run has none of these and does not load with them. 0.10 code refuses a 0.11 run.

## Stand-ins

- `app/migration/prepared_target.py`: `PreparedTargetSchema`, the default `SchemaMigrator`:
  checks a prepared target (the F1 pre-flight, moved here from `scripts/run_repair.py`).
- `app/schema/migrator.py`: `LiveSchemaMigrator`, which creates the tables and copies the rows (`docs/oracle-copy.md`).
- `backend/tests/contract_fakes.py`: `FakeMigrationEngine` (returns the sample run),
  `FakeSchemaMigrator`, `RecordingProgress`.
- `backend/tests/fixtures/migration_run_sample.json`: a real run of the sample (real converter,
  deployer and repair loop on PostgreSQL; Oracle's recorded answers; Gemini off), made by
  `scripts/build_run_fixture.py`.
