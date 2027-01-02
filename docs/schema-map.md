# Schema maps

A project's **schema map** says which PostgreSQL schema each Oracle schema becomes. It is the first
part of the schema-aware migration milestone; translation, routing and target planning build on it.

## The map

```json
{"legacy": "public", "hr": "hr_target"}
```

* Kept with the project (`projects.schema_map`, with `projects.schema_map_version` and
  `projects.schema_map_state`). A new project starts with the **upload schema to `public`**:
  `{"legacy": "public"}`, or the schema `ORACLE_USER` names (`app/upload_schema.py`, the check the API and the
  worker start with). If `ORACLE_USER` names no schema, the project has no map. The upload schema is the schema of every unqualified name in the uploaded files.
* **Every run takes a snapshot** (`migration_runs.schema_map`) when it is created, and uses only that.
  Snapshots are never rewritten.
* An Oracle schema that is **not in the map is never given a default**: its objects go to REVIEW.

## The state: a run needs an established map

| State | Meaning | Runs and fix checks |
|---|---|---|
| `established` | An engineer set or confirmed the map, or it came from a valid `ORACLE_USER` when the project was created. | allowed |
| `unverified` | A map is stored, but nothing shows that it is right. | blocked |
| `missing` | There is no map (`NULL`). | blocked |

`app/schema/map_state.py` holds the rule. **A missing map is never read as a default**, and no map is worked
out from a run's object ids.

* Starting a run and submitting a fix answer 409 with the reason. The worker checks again before it takes the
  lease, on every delivery and retry, and once more after it. What it refuses ends as `failed`, with the reason.
* **Every queued run and every fix check needs a snapshot equal to the project's established map.** If the map
  changed, start a new run. Maps are compared by their canonical contents: key order, spelling that normalises
  to the same name, and the version number do not matter.
* A run with no snapshot is never run or fix-checked: it may be one whose snapshot was lost.
* `POST /projects/{id}/schema-map/confirm` with `{version, reason}` establishes the stored map as it is.
  `PUT /projects/{id}/schema-map` establishes a new one. Both need the engineer role, and each stores its audit
  event in the same transaction as the change. Reading a map never changes its state.

### Migration 0007

Revision 0006 gave every project a default map that nothing had shown to be right. Revision 0007 decides each
project once, from the database alone, and records why (`audit_events`, action `schema_map_repair`):

* A recorded change or confirmation is restored. If the current map is another one that no record explains, the
  record of a change was lost: the current map is kept, unverified. A record counts only in the exact shape, and
  with the exact actor, that the application or 0007 writes.
* A project 0006 wrote gets `{schema: public}`, unverified, if its runs without a snapshot show exactly one
  schema. Otherwise its map is missing, and the old map is kept in the audit entry.
* Every other project keeps its map, unverified.

After the upgrade, an engineer opens each blocked project and confirms or sets its map.

These commands would lose data or let older code use an unconfirmed map, so they are refused. There is no override:

| Command | Refused while |
|---|---|
| downgrade 0007 to 0006, or `alembic stamp 0006` | any project is missing or unverified (they are named) |
| downgrade or stamp below 0006 | any run holds a snapshot, or the current map of any project has no trusted record (they are named; a default nobody changed may go) |
| downgrade below 0004 | any map decision is recorded in `audit_events` |
| `alembic stamp --purge` to anything but the newest revision | any of the above holds |
| `--sql` scripts through 0007, or down through 0006 or 0004 | always: a script cannot check the data |

`alembic stamp head` on a database at 0006 marks 0007 as applied without running it. This is not refused. A later
downgrade then fails with an error and changes nothing. Use `alembic upgrade head`.

A downgrade to 0006 does not bring back the column default that 0006 set, so older code that sends no map gets
an error instead of an invented one. The check cannot stop a manual `DROP TABLE`, rows deleted by hand,
or an older copy of the code. A revision that commits midway
(`autocommit_block`) would break it.

## Rules (`app/schema/schema_map.py`)

| Rule | Why |
|---|---|
| Oracle names are normalised as object ids are: lower case, quotes removed only where Oracle would fold them (`LEGACY` = `legacy` = `"LEGACY"`). A quoted, case-sensitive name (`"Legacy"`, `"legacy"`) is a different schema to Oracle; it can never be a map key, and nothing ever maps it to its upper-case look-alike (F1). Two spellings of one schema in a map are refused. | The map and every object id must agree, and object ids fold case, so a quoted look-alike is refused or sent to a person rather than mixed up with LEGACY. |
| PostgreSQL names must pass `check_target_schema`: plain lower-case identifiers, not reserved, not `pg_*` or `information_schema`, at most 63 characters. | They are written unquoted into generated SQL. Nothing is quoted or escaped: an unsafe name is refused. |
| Two Oracle schemas may not share a PostgreSQL schema. | Their objects could collide by name. |
| The upload schema must be in the map and map to `public`. | The deployer and the test runner create and run every object in `public`; another target comes with restricted deployment (M3a part 2). |
| At most 50 entries. | |

Every problem is reported at once.

## Translation and routing (part B)

A run, and every fix check of it, is analysed, translated and routed with the run's snapshot
(`app/schema/active.py`: `execute_run` and `execute_fix` set it; outside a run there is no map, and code that needs one raises
`NoSchemaMapInUse`).
A snapshot that no longer validates (for example, `ORACLE_USER` changed since the run was queued)
fails the run before anything runs: "The run's schema map cannot be used: ...".

**What the rules write** (with `{"legacy": "public", "hr": "hr_target"}`):

| Oracle | PostgreSQL |
|---|---|
| `legacy.emp_seq.NEXTVAL`, `HR.EMP_SEQ.CURRVAL` | `NEXTVAL('public.emp_seq')`, `CURRVAL('hr_target.emp_seq')` |
| `LEGACY."EmpSeq".NEXTVAL`, `"LEGACY"."EmpSeq".NEXTVAL` | `NEXTVAL('public."EmpSeq"')`: the object's quoted case is kept (#32) |
| `"Legacy".t`, `"Legacy".s.NEXTVAL`, `"Hr".x%TYPE` | not converted: `"Legacy"` is another schema to Oracle, never LEGACY (F1) |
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

## Planning, testing and running across schemas (part C2)

* **M3a planning** (`app/schema/ddl.py`) puts every table and sequence in the schema its Oracle schema
  maps to (`hr.employees` → `hr_target.employees`). A foreign key across schemas is created when both
  tables are planned (`public.employees.hr_emp_id → hr_target.employees`), and refused, with its table,
  when the other side is unmapped or refused. `target_schema` moves only the upload schema's objects
  (part 2 creates into an empty schema); two Oracle schemas may never share a target. The plan lists
  its `target_schemas` and its foreign-key `references` (the dependency graph across schemas).
* **The run** treats a table or sequence of an unmapped schema as *needs a person* and blocks what uses
  it (G5), but no longer stops the whole run: the mapped schemas are converted and tested.
  The same goes for a table that cannot be migrated because of **where its foreign keys lead** (directly or
  through other tables): to a table of an unmapped schema, to one the upload does not define (also when it is
  named like one of Oracle's own, such as `user_errors`), to a view, or to one with a column type PixelVyne has
  no rule for; and to one whose name does not tell which table it is (next point). Each ends `needs_human` with every bad reference named, whatever
  the target holds, and is not watched by the test harness. Every other table must still be in the target
  exactly as its DDL says: a supported table that is missing or different stops the run, as before.
* **Which table a foreign key names** is never guessed. `REFERENCES dept`, without a schema, in a table of
  another schema than the upload's (`CREATE TABLE hr.emp`) may mean `hr.dept` or the upload schema's
  `legacy.dept`. Which one Oracle takes has not been verified on Oracle, so `hr.emp` needs a person, the
  finding names both tables, and what deletes from either or changes its key is blocked; both tables, and
  anything else that uses them, go on. Write `REFERENCES hr.dept` to settle it. A key to a quoted, case-sensitive name
  (`"Hr".dept`, `hr."Dept"`) is not a key to `hr.dept`, also when the table has another key that is; and one to a
  quoted name with a space or another sign (`"MY DEPT"`, `"MY-DEPT"`) is not a key to `mydept`. Both need a person. `"Hr"."DEPT"` is not a table of the schema `HR`, so it
  is never looked for where the map puts `hr`. In the target, a key is compared by the PostgreSQL schema and
  table it leads to: one into a schema that is merely called `hr`, while the map puts `hr` in `hr_target`, is a
  difference, and so is one to `hr_target."Dept"`.
* **Columns.** Oracle types are read as they are written: `LONG` is `text` in the target; a `numeric` column
  there is a difference that stops the run. A column
  PixelVyne has no approved rule for makes its table `needs_human`, whatever the target holds, and blocks what uses
  the table: `RAW`, `TIMESTAMP WITH TIME ZONE`, `BINARY_FLOAT`, `BINARY_DOUBLE`, a column declared without a type
  (`d REFERENCES dept (id)`, `total AS (a * 2)`), an identity or computed column, a `COLLATE` clause, and a quoted
  name that is not the plain upper-case one (`"Amount"`, `"UNIT PRICE"`; `"AMOUNT"` is `amount`). A target column
  that generates its own values where the Oracle column does not is a difference too.
* **Readiness** stops a table whose foreign key references a table of an unmapped schema, or does not tell its table, and everything that
  uses it, with an `EXTERNAL_REFERENCE` finding on the key's line; `blocked_by` names the unmapped table,
  or each table the key may mean as an unresolved reference.
  A table with an unsupported column type, and one that references it, gets a `REVIEW_FEATURE` finding
  (`UNSUPPORTED_TABLE`). A table or view is not stopped only because its trigger is: the trigger and the code that
  fires it are. That includes a compound trigger (always `COMPOUND_TRIGGER`, for review) and an `INSTEAD OF`
  trigger on a nested table of a view.
* **What a set-aside table blocks** is more than the objects that name it (`app/migration/table_reach.py`): a
  routine with a variable or parameter of type `emp.sal%TYPE` or `emp%ROWTYPE`; one that deletes from, or
  changes the key of, a table that `emp` references, also through a view, a trigger or several `ON DELETE
  CASCADE` tables; one that names `emp` anywhere in a `FROM` clause, `MERGE` or `INSERT ALL` (after a comma, in
  brackets, with no space before a quoted name); and everything that uses those. An object that **fails in the
  run** blocks by the same rules, so a routine that can fire a failed trigger only through a cascade, a view, a
  package or another routine never passes. A `FROM` clause is not parsed form by form: a name in it that could
  be the table counts, and when it cannot be told which column a statement changes, the routine is blocked. A
  column, alias or longer name that only looks like the table (`status` in a select list, `ON` or `USING`; `dual`
  beside a table `d`) does not count, except in code where removing a comment joined two words (`d/*c*/ual`), which
  is read the wider way. The conversion order follows these links too, because a failure can stop only what comes after it; the impact
  analysis keeps the parser's.
* **Cycles**: tables whose foreign keys reference each other (`dept` and `emp`) and everything that uses them
  are checked and converted like any other. Routines or triggers that need each other cannot all come after what
  they need: one that passed before another member of its cycle failed ends `needs_human`, with its evidence. Once that
  member is fixed, the fix check tests it again and counts the result.
* **Constraints** are read wherever the upload declares them: in `CREATE TABLE`, on a column or on their own, named
  or not; in `ALTER TABLE ... ADD` and `MODIFY`; and as `CREATE UNIQUE INDEX`; also in another file,
  before the table, or beside PL/SQL. A run compares each with the prepared target and creates none. One missing
  there, and one Oracle does not have, is a difference that stops the run.
  * A `CHECK` is compared by what it allows, however it is written: numbers and texts with a column of that kind, two
    columns of one kind (numbers, texts, `DATE`s), `IN`, `BETWEEN`, `IS [NOT] NULL`, `AND`, `OR`, `NOT`. Anything
    whose meaning could differ (a function, arithmetic, `LIKE`, the order of texts, `''`, a date literal) has no rule.
  * A foreign key must also work as Oracle's does. `DEFERRABLE`, `INITIALLY DEFERRED` and `NOVALIDATE` (PostgreSQL's
    `NOT VALID`) are compared both ways. `ON UPDATE`, `MATCH FULL`, checks that are switched off, and a deferrable
    primary or unique key are always differences, because Oracle has none. States that contradict each other, and a
    `NOVALIDATE` key in a table whose `ALTER TABLE` says `ENABLE CONSTRAINT`, need a person.
  * A unique index and a `UNIQUE` key over the same columns are the same rule, in any order of the columns.
  * The **table** needs a person, and only what uses it waits, when a constraint has no rule: `DISABLE`,
    `NOVALIDATE` or `DEFERRABLE` on anything but a foreign key, a `CHECK` that is not read, a unique index on an expression or one that is also dropped,
    `DROP CONSTRAINT` and other changes that are not read, an `ALTER TABLE` that gives a constraint and also does
    something that is not read, a partition clause or anything else but storage after the columns.
  * SQL*Plus commands between the statements (`REM`, `PROMPT`, `SET`) are not read as SQL.
  * An `ALTER TABLE` that names no schema means the upload schema's table. When there is none, a table of that name in
    another schema needs a person.
  * Known limits: PostgreSQL allows two rows with the same partly empty key of several columns, which Oracle refuses. The
    order of a table's columns is not compared.
* **Columns** that `ALTER TABLE ... ADD` adds and `MODIFY` changes (type, default, `NOT NULL`, keys and `CHECK`s written on
  them) are part of the table, wherever in the upload they stand, one or several, also beside a constraint. The target
  is compared with the table as it is after them. An `ALTER TABLE` is taken to run after the `CREATE TABLE`.
  * The **table** needs a person, and only what uses it waits, when a clause beside such a column is not read (`DROP
    COLUMN`, a partition, `ENABLE ROW MOVEMENT`), for `MODIFY (c NULL)`, for a column that is added twice, changed but
    declared nowhere, given two types or defaults by several statements, or also dropped or renamed; and for
    everything that also needs one in a `CREATE TABLE` (identity, a type without a rule, a quoted mixed-case name).
  * An `ALTER TABLE` before its `CREATE TABLE` in the same file differs from the upload: an older table may be meant.
  * An `ALTER TABLE` that only does something else (`DROP COLUMN`, a partition) is not read here; the table then needs a sign-off (below).
* **The test harness** names every table by a key: `employees` in the upload schema, `hr.employees` in
  another (`app/validation/table_names.py`). Generated cases, the data sample, fixture rows, the watched
  tables and their diffs use keys; Oracle reads `HR.EMPLOYEES`, PostgreSQL `hr_target.employees`. So a
  routine reading HR tables gets HR's key columns, samples and fixture rows, and same-named tables never
  share them. Tables of an unmapped schema are not watched (their users are not tested).
* **Calls without brackets.** Oracle calls a function without parameters without brackets
  (`RETURN fin_total + hr_total`). Such calls are now dependencies and are written `FIN_TOTAL()` in
  PostgreSQL (which would read a bare name as a column). A parameter, variable, loop index, column or
  alias of the same name hides the function, as in Oracle; a statement `log_run;` is always a call.

The LEGACY / HR / FINANCE scenario (`samples/multi_schema/`) runs through the whole pipeline in
`backend/tests/test_multi_schema_pipeline.py`: the M3a plan creates the target, the prepared-target
check finds each table in its own schema, the converter and the restricted deployer put the LEGACY
routines in `public` reading `hr_target`, and they pass their tests on PostgreSQL. Only Oracle's answers
are written by hand there (no live Oracle runs are authorised).

## Corrections and decisions (17 Dec review)

* **F1 quoted schema identity.** `"Legacy"` (quoted, not all upper case) is never LEGACY: the map refuses
  it as a key, the translator reports it, anchored types refuse it, and readiness stops an object using it
  with the real reason ("a quoted, case-sensitive name, which Oracle keeps apart from LEGACY") instead of
  "in no uploaded file". `"LEGACY"` is LEGACY, as in Oracle. A `CREATE` in such a schema refuses the upload
  (part C).
* **F2 views.** A view calls a parameterless function written without brackets (`SELECT cnt AS n`
  becomes `CNT()`), as routines do. A column of an uploaded table **or view**, a column alias in the same
  statement, or a local of the same name wins over the function, and the parser's dependencies follow
  the same rules.
* **F3 scripts.** `record_generic.py`, `run_repair.py`, `run_validation.py` and `run_edge_cases.py` watch and
  sample tables by key (`employees`, `hr.employees`), mapped schemas only. A guard test fails if any script
  or module lists tables by bare name again.
* **D1** `--schema-map FILE` on `migrate.py` and `record_generic.py` (the scripts that take any folder): a
  JSON object validated as `PUT /schema-map` validates it, in force for the whole run. Without it, the
  default map (upload schema to `public`), as before. `run_repair.py`, `run_validation.py` and
  `run_edge_cases.py` run the fixed single-schema sample, so they use the sample's map.
* **D2** An upload with no object in the upload schema (`ORACLE_USER`) is not reinterpreted: each schema
  keeps its name and needs its own map entry. Readiness adds one warning saying so.
* **D3** A routine or package with `AUTHID CURRENT_USER` goes to review when several schemas are in play
  (the map has more than one, or it uses another schema): Oracle resolves its names in the caller's
  schema, which is not known. Single-schema projects are unchanged.
* **D4** `GET /schema-map` returns the upload schema to viewers: it is metadata, not a credential.
  Changing the map stays engineer-only.
* **No statement is skipped silently** (`app/parsers/statements.py`). Each statement of the upload becomes an
  object, or is a SQL*Plus command that only shows or formats, or the end of a transaction, or gives a warning
  `STATEMENT_NOT_READ` with its file and line: `CREATE TYPE`, materialized views, temporary tables, indexes,
  `ALTER TABLE ... ADD CONSTRAINT`, `GRANT`, seed rows, anonymous blocks, `@script`, and anything PixelVyne has
  never heard of. Rows, grants and comments of one table share one warning. It stands on the object the statement
  names, else on the first of the file. It stops nothing, so a person has to judge what the missing statement
  means. An upload with such statements and no object at all is refused. A `FORCE VIEW` is read as a view.
* **What an unread statement can have changed never ends plain `passed`** (`app/migration/unverified.py`, contract
  0.9). It ends `passed_needs_review` at best, with a reason that names the statement, its file and line; a known
  mismatch still ends `needs_human`. The rules, in this order:
  * Statements that change no definition count for nothing: rows, grants, comments, transactions, `ANALYZE`, and
    what only creates something new or something PixelVyne does not migrate (types, materialized views, temporary
    tables, synonyms, `ALTER ... COMPILE`). Also a plain `CREATE INDEX` on columns, `RENAME CONSTRAINT`,
    `ALTER TRIGGER ... ENABLE` of a trigger that is not created `DISABLE`d, `ALTER SESSION` with only settings that
    change no definition (NLS formats, language, `EVENTS`, parallel DML; not `CURRENT_SCHEMA` or
    `NLS_LENGTH_SEMANTICS`), and `@file` without parameters when that file is in the upload.
  * `ALTER` or `DROP` of a table, view, sequence, trigger, routine or package, `RENAME`, and `CREATE [UNIQUE |
    BITMAP | MULTIVALUE] INDEX` change the object they name. So does an object that was read only in part. What
    changes a package changes its routines. `DROP` and `ALTER INDEX` change the table of a unique, bitmap or
    expression index that the upload creates.
  * A `DROP` that certainly runs before the `CREATE` is the usual clean-up and counts for nothing: earlier in the
    same file, in a file that some script of the upload runs, if every script that runs it runs the `CREATE` after it;
    or, when no script runs either file, in a file of the same folder with a lower leading number (`00_drop.sql`,
    `01_tables.sql`), if sorting by name gives the same order (not `9_drop.sql`, `10_tables.sql`).
  * A name that is not in the upload counts for nothing (unless the upload has synonyms: then any object). But when
    the upload has nothing of the schema that the statement names, an object of that name is taken to be meant.
  * A `REFERENCES` in such a statement also concerns the referenced table: that table keeps its result, and code
    that deletes from it or updates its key needs the sign-off.
  * Everything else can change anything: an anonymous block, `EXEC`, `CALL`, `@script`, `CONNECT`, `DEFINE`,
    other `ALTER SESSION`, a statement PixelVyne does not know. Then every object of the upload needs the sign-off.
  * When a statement of the second kind names no object that can be read, the upload is refused.
  * What depends on such an object, in any way that would block it had the object failed, is still converted and
    tested, and also ends `passed_needs_review` at best, naming the object. Everything else is untouched.
* **A unique key of several columns that can hold NULL never ends plain `passed`** (`app/migration/null_uniqueness.py`).
  With `UNIQUE (a, b)`, Oracle refuses a second `(1, NULL)`; PostgreSQL accepts it, because no NULL equals another.
  `NULLS NOT DISTINCT` is no way out: it also refuses a second `(NULL, NULL)`, which Oracle accepts. So the table, and
  what depends on it, ends `passed_needs_review` at best, with a reason that names the key and its nullable columns. It
  holds for constraints and unique indexes, inside or outside the `CREATE TABLE`; not for a key of one column, nor when
  every column is `NOT NULL`, in the primary key or has `CHECK (... IS NOT NULL)`. A difference in the target still ends
  `needs_human`.
* **An unclear end of a statement refuses the upload**, with the file and line: code after a PL/SQL unit without
  a line with only `/` between them, another statement or a SQL*Plus command at the start of a line after SQL
  without its `;`, a string or comment that is never closed, and a `CREATE` that would be lost for another
  reason. Oracle's tools take such text as one statement. Two things may follow without a `/`: the other half of
  the same package, and behind a package a `GRANT`, `REVOKE`, `COMMIT` or display command, which is only listed.
  After SQL without its `;`, two things are not noticed: a statement on the same line, and a line that starts
  with a word PixelVyne does not know, or with a rare SQL*Plus command (`GET`, `RUN`, `COPY`). Oracle rejects
  both.
* **Synonyms** are not supported: a `CREATE SYNONYM` in the upload is not followed, and an object using
  one is stopped with "a synonym for …: synonyms are not supported" (never "in no uploaded file").
* **A name that is both a schema and a package** (`HR` the schema, `hr` a package of LEGACY): `hr.f` is
  not guessed; the parser keeps it unresolved and readiness asks a person, and the translator refuses it.

## Quoted, case-sensitive object names (17 Dec validation)

A table, view or sequence declared with a quoted name that is not all upper case (`CREATE TABLE "Emp"`) is a
different object to Oracle from `EMP`, but object ids, test keys, the prepared-target check and the M3a plan
all fold names to lower case. Traced end to end, that could make the test harness sample, seed and watch
`EMP` / `emp` instead of `"Emp"`, so a routine writing `"Emp"` could pass with its writes never compared.
Until such names are supported:

What happens to each kind of object (checked again on 21 Dec):

| Object | Readiness route | In a run |
| --- | --- | --- |
| the quoted-case table or sequence itself | `schema` (decided by the target check) | `needs_human` (schema outcome `missing`, with the reason) |
| a table whose foreign keys lead to it, directly or through other tables | `schema` | `needs_human` (schema outcome `missing`, "it references ...") |
| a quoted-case view itself | REVIEW (`QUOTED_NAME`) | `needs_human` |
| a routine, view or trigger that uses it directly | REVIEW (`QUOTED_NAME`) | **blocked**: `not_converted`, `blocked_by` names it |
| an object that reaches it through others (a routine using a view of `"Emp"`) | `rules` | **blocked**: `not_converted`, `blocked_by` names it |
| a routine that can run SQL given as text (`EXECUTE IMMEDIATE`, `OPEN rc FOR v_sql`, `DBMS_XMLGEN`, ...), or has a string naming it outside a message (see below) | REVIEW (`QUOTED_NAME`) | `needs_human` (never converted) |

**A quoted name no object id can hold** (`"My Table"`, `"a-b"`: something other than letters, digits, `_`, `$` and
`#`) is stricter than the table above. The upload is no longer refused as a whole. Every object that uses the name,
or reaches it, ends `needs_human` with a reason that names the place and the name (`parsers/unsupported_names.py`).
"Reaches" includes views, routines, `%TYPE`, synonyms, triggers fired by a change (also through a view or an
`ON DELETE` action), a change to the parent of a stopped table, and SQL given as text. A name in the code of a package
itself stops every member. Every such name counts as an outside object, in any position, unless the code proves that it
is its own (`parsers/quoted_uses.py`): an alias inside the SQL statement that has it, a label, a parameter, a variable
declared there, or a column that an uploaded table named by the same statement declares. A table, view
or sequence declared with such a name is shown under a stand-in id (`unsupported_name_...`). The whole upload is still
refused when a statement that is no object has the name (an `ALTER TABLE`, an index, a grant, a materialized view), or
when the text does not say for certain who reaches it: a statement the parser does not read uses a stopped object, a
"/" is missing between two objects, or a trigger's table cannot be told.

Blocked objects are never converted or tested; REVIEW objects go to a person, so neither passes on its own
(these rules apply only while the upload declares a quoted-case name; nothing changes for other uploads). In
detail:

* the prepared-target check does not look for the object, or for a table whose foreign keys lead to it (a
  folded name could find another table): each is `missing` with the reason and blocks only what uses it, and
  never stops the rest of the run; a run also overrides any other migrator's answer for them the same way;
* the M3a plan refuses it, and any table whose foreign key references it (the earlier name check looked only
  at the folded id, so `"Emp"` would have been planned as `public.emp`);
* a human fix is refused before any check for the object, for anything that reaches it directly or through
  other objects, and for a routine that can run SQL given as text (below), because the harness cannot
  see it; when a fix
  for another object is verified, a connected object that reaches it is not re-tested, and the verdict says so;
* the harness never samples, seeds or watches it; a table whose foreign keys lead to it is not watched
  either (its rows may still be sampled, but everything that uses it is blocked, so no test reads them);
  `record_generic.py` does not record the routines that use it directly (it prints which, and why);
* SQL run from text is handled conservatively, because a name built at run time (`'"Em' || 'p"'`,
  `CHR(34) || 'Emp' || CHR(34)`) cannot be ruled out. A routine counts as able to run SQL given as text when
  it has `EXECUTE IMMEDIATE`, `OPEN cursor FOR` a string or a variable (with or without space after `FOR`:
  `FOR v_sql`, `FOR(v_sql)`, `FOR'...'`, also across a line break or a comment, including comments with no
  space around them, such as `FOR/*c*/v_sql`, `EXECUTE/*c*/IMMEDIATE`, `BEGIN/*c*/OPEN` or
  `OPEN/*c*/rc/*c*/FOR/*c*/v_sql` (the parser reads each comment as a separator). `FOR` is looked for up to
  about 600 characters after `OPEN`, with whitespace and line breaks counted as one space. An explicit cursor
  whose name ends in `FOR` and that is opened with arguments (`OPEN c_for(1)`) also counts: a cautious refusal), or a call into a package with one of
  the prefixes Oracle uses for its own packages: `DBMS_`, `APEX_`, `UTL_`, `OWA_`, `CTX_`, `HTMLDB_`, `WWV_`
  (also written with `SYS.` in front, or quoted; a local package with such a name counts too). A package
  qualified by another owner is **not** recognised (`XDB.DBMS_XMLSCHEMA`, `FLOWS_030000.WWV_FLOW_...`; an owner
  whose name ends in `SYS`, such as `CTXSYS.CTX_QUERY`, happens to be), nor are synonyms of these packages or packages without one of the prefixes
  (`SDO_`, `SEM_APIS`...): a known gap, covered only when a string in the routine names the object (below).
  Examined and not counted:
  all of `DBMS_OUTPUT`, `DBMS_LOB`, `DBMS_RANDOM`, `DBMS_LOCK`, `DBMS_APPLICATION_INFO`, `DBMS_CRYPTO`,
  `UTL_RAW`, `UTL_ENCODE`, `UTL_I18N`, `UTL_FILE`, `UTL_SMTP`, `UTL_MAIL`; and only these members of
  `DBMS_UTILITY` (`FORMAT_ERROR_BACKTRACE`, `FORMAT_ERROR_STACK`, `FORMAT_CALL_STACK`, `GET_TIME`,
  `GET_CPU_TIME`, `GET_HASH_VALUE`, `COMMA_TO_TABLE`, `TABLE_TO_COMMA`, `NAME_TOKENIZE`, `DB_VERSION`,
  `PORT_STRING`, `CURRENT_INSTANCE`) and of `DBMS_ASSERT` (`NOOP`, `ENQUOTE_NAME`, `ENQUOTE_LITERAL`,
  `SIMPLE_SQL_NAME`, `QUALIFIED_SQL_NAME`). Any other package or member, such as
  `DBMS_UTILITY.EXEC_DDL_STATEMENT` or `ANALYZE_SCHEMA`, counts until it is examined. A static
  `OPEN cursor FOR SELECT` / `WITH` (with any brackets, comments or line breaks, also for a cursor named like
  `rc_for`, and also with a comment and no space around it: `OPEN rc_for FOR/*c*/SELECT`) does not count.
  In every upload, with or without a quoted name, such a routine also stops for a person, with everything that
  uses it (`DYNAMIC_SQL`): nothing here can know what the text will do.
* a string naming the object also counts: its declared name (`"Emp"`) for routing, and the name quoted or
  bare (`'Emp'`) for human fixes, because code inside or outside the upload could run it
  (`util_pkg.exec_sql('DELETE FROM "Emp"')`). The one exception is a string passed straight to a message
  call (`DBMS_OUTPUT.PUT` / `PUT_LINE`, `RAISE_APPLICATION_ERROR`, `DBMS_APPLICATION_INFO.SET_MODULE` /
  `SET_ACTION` / `SET_CLIENT_INFO`), such as `'Emp not found'`: a message cannot be run as SQL.
* a routine that can run SQL given as text, or holds such a string, goes to REVIEW in a run; a human fix is
  refused for it, for anything that uses it, directly or not, and for a routine whose source cannot be
  read. Not covered: a routine that only writes to a table whose trigger runs such SQL. That routine is
  blocked in a run (it gets no fix ticket), because the trigger, which goes to REVIEW, is in its failure
  path.
* a reference spelled differently from the declaration (`emp` where the upload declares `"Emp"`) is stopped
  with "the upload declares "Emp"", never "in no uploaded file".

A quoted upper-case name (`"EMP"`, `"DEPT"`) is `EMP` to Oracle and is handled as before. #32's translation
of quoted sequence names (`NEXTVAL('public."EmpSeq"')`) is unchanged, but a routine using an uploaded
`"EmpSeq"` now goes to review, because the target check could not verify that sequence.

**Invoker rights in a single-schema project.** A routine or package member with `AUTHID CURRENT_USER` is
converted, but needs a person's sign-off (`passed_needs_review`): it was tested with the owner as the caller,
and a caller from another schema would resolve its names differently in Oracle. With several schemas in play
it goes to review before conversion (D3). A human fix for an invoker-rights routine keeps the same caveat: at
best it is `verified_impact_incomplete`, "needs sign-off", never plainly `verified`; on the Gemini route the
result's warnings name invoker rights as a reason for review.

**The command-line scripts.** `migrate.py` and `record_generic.py` take `--schema-map FILE`; a map that fails
validation stops them before they read the target environment or connect to either database. Without it they
use the default map, as before. `run_repair.py`, `run_validation.py` and `run_edge_cases.py` run the fixed
single-schema sample: they refuse `--schema-map` (an argument error, before any connection) rather than ignore
it, and watch the sample's tables by key, which for one schema are the table names they used before.

## What the tests prove, and what they do not

The LEGACY / HR / FINANCE scenario checks every PixelVyne stage against PostgreSQL, with Oracle's answers
**written by hand** from the seed rows. It shows the stages carry schema identity correctly; it does not
show that Oracle returns those answers, and it is not evidence of Oracle-to-PostgreSQL result parity.
Oracle's name-resolution rules (owner's schema, invoker rights, bare calls, schema-versus-package
precedence, quoted names) are implemented from Oracle's documented behaviour and are unverified against a
live Oracle database.

Not yet:

* Routines, views and triggers outside the upload schema are not deployed (REVIEW).
* The upload schema must map to `public` until the restricted deployment role exists (an interim rule,
  not a lasting assumption: part 2 lifts it).
* Creating the plan in a target with the restricted role (M3a part 2) is the next part.
* Quoted mixed-case table, view and sequence names (`"Emp"`, `"EmpSeq"`) are not supported (see below).
* Real runs need Oracle, which is not authorised here; generated cases for HR tables are untested on Oracle.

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
