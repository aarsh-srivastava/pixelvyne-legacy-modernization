# Oracle case collection: what PixelVyne does with 385 hand-written Oracle uploads

This is a diagnostic collection. It records what PixelVyne should do with each Oracle object and what it does
today. It changes no product code and fixes nothing: every defect it shows is listed below with a finding id and a
minimal reproduction, and the tests that show it are strict expected failures.

Base: `233623f` (the reviewed head of the schema-map work, branch `feat/schema-map-corrections`).

**What a green result means, and what it does not.** A case "passes" when PixelVyne's real analysis and pipeline
reach the outcome the case expects. Oracle's side of every hand-written test is written by hand in the case file,
from Oracle's documented behaviour; no Oracle database was run. A passing case is therefore never proof that the
converted object behaves like Oracle.

## Layout

```
backend/tests/oracle_cases/
  cases/<category>/<id>.sql   one file per case: a header, then the Oracle source (one or more files)
  manifest.json               the index of the cases (checked against the files by a test)
  catalogue.py                reads and checks the case files; the header keys are documented there
  runner.py                   runs a case through the analysis and the pipeline and judges every object
  known.py                    the findings below, and the exact verdicts each case shows today
  targets.py                  what the target check says about targets prepared by a person
backend/tests/test_oracle_case_collection.py   the pytest module
scripts/run_oracle_cases.py                    the command-line runner (deterministic JSON output)
```

A case header holds the id, category, title, `why` (the justification of the expected outcome), one `expect`
line per object the analysis must discover, and optionally routes, dependencies (`dep`, `nodep`), readiness
findings, `blocked`, the run status, the schema map, `uncertain`, and hand-written tests (`test:` lines with
Oracle's answer). Tables and views are kept in their own file of the case, so no case depends on D2 (mixed files).

### Expected outcome classes

| Class | Allowed final status | Used when |
| --- | --- | --- |
| `pass` | `passed` | a correct conversion is plausible and a hand-written test proves it; for a table or sequence, the product's own planner and target check agree with the Oracle DDL |
| `convert` | `passed` or `passed_needs_review` | the product supports it, but no test here can run for it (5 objects: members of refused uploads, the second half of a cycle, and tg-019) |
| `not_pass` | anything but `passed` | PixelVyne cannot establish the behaviour ("must not pass silently") |
| `stop` | `needs_human` or `not_converted` | today's product rules say it must not be converted: D5 review features, a missing rule, quoted names, the schema map, Gemini off, or behaviour that the upload cannot settle |

Totals over the 652 expected objects: 403 `pass` (204 of them tables and sequences), 5 `convert`, 37 `not_pass`,
207 `stop`. An `uncertain` case never expects `pass` for its uncertain object.

### Verdicts

Most serious first. A failing hand-written test is a verdict whatever class the case expects.

| Verdict | Meaning |
| --- | --- |
| silent drop | an object of the upload is in no result and no finding says so |
| incorrect pass | `passed` where it must not pass, or converted and deployed (`passed_needs_review`) where it must be stopped |
| crash | an exception, an `error` outcome, or a failing statement of the product's own plan |
| wrong conversion | a hand-written test failed, or the converted code failed on PostgreSQL. The test caught it; without the test the object ends `passed_needs_review` |
| test order | the test ran before the other half of a dependency cycle was deployed; the code itself is not shown to be wrong |
| comparator gap | both databases raise the same error, but the comparator has no common category for it |
| unnecessary refusal | stopped for a wrong reason, although the product has the rules for it |
| analysis | the analysis differs from the case (objects, routes, dependencies, findings) |

## How the cases are run

* **Analysis** (every case, no database, in the default test run): `orchestration.pipeline.analyse` with the
  case's schema map in force.
* **Pipeline** (PostgreSQL): `PipelineEngine.run_migration`, as the demo engine runs it, on a throwaway database per
  case on the test server (dropped afterwards): the real rules converter with Gemini off, the restricted deployer,
  the repair loop, `PreparedTargetSchema`, and validation as `pv_runner` with the product's comparator. Two parts
  differ from `demo_engine.run_demo_migration`, as in `tests/test_multi_schema_pipeline.py`: the target's tables
  and sequences are created by the product's planner (`schema/ddl.plan_schema`) from the case's own DDL instead of
  the sample's, and Oracle's answers come from the case instead of the sample's recording. The case's trigger
  actions are added to the trusted set (`validation/actions.py`) for that run only; every other check of an action
  still applies.
* **Hand-prepared targets** (PostgreSQL): the 25 rows of `targets.py`, through the demo engine's target check.
* The default test run runs 40 representative cases on PostgreSQL; `PV_ORACLE_CASES=all` runs all 385. The default
  is for quick feedback only: see "Before a merge" below.
* **Columns that hold the clock** (`masked` in the test: tg-002, tg-003, rt-018). The stored value must lie between the
  PostgreSQL server's own clock read just before and just after the test, in whole seconds, with no margin. The
  target database of such a case gets a fixed-offset time zone in which it is about midday. So midnight is always
  hours away, the zone has no summer time, and neither the test machine's clock nor its time zone plays a part. A
  value that lost its time of day (`TRUNC(SYSDATE)`), an old value and a missing one all fail; a mutation test
  proves the first for each of the three.
* **Known findings** are strict expected failures that accept only the documented verdicts (kind, object and a
  fragment of the text). A fixed defect, a changed verdict and a broken runner all fail the suite; tests prove the
  last two.

```bash
cd backend
export PV_ENV=development PV_TEST_ADMIN_URL=postgresql://user:pw@localhost:5440/postgres   # a throwaway server
python -m pytest -q -p no:cacheprovider tests/test_oracle_case_collection.py                     # default
PV_ORACLE_CASES=all python -m pytest -q -p no:cacheprovider tests/test_oracle_case_collection.py # every case
cd ..
python scripts/run_oracle_cases.py --pipeline -o oracle-cases.json      # JSON results and a summary
python scripts/run_oracle_cases.py --pipeline --no-hand-tests            # as an ordinary upload: no tests
python scripts/run_oracle_cases.py --pipeline --markdown                 # the table in the appendix
```

Two runs of the script on the same code give byte-identical JSON (checked).

### Before a merge

Run **every** case (`PV_ORACLE_CASES=all`, with `PV_REQUIRE_DB=1` and a throwaway PostgreSQL) before each merge that
touches `backend/app/`, on the merged code. A green default run is not enough: the 40 default cases have missed
changes in behaviour that the full collection shows. CI runs only the default cases, so this is a manual step.

### What changed since the results below

The results, the findings and the appendix describe the base `233623f`. The case files, `known.py` and `targets.py`
describe the code they stand next to. The pull requests merged since then changed these cases:

| Cases | Now | Because of |
| --- | --- | --- |
| pk-021, pk-030 to pk-033 | as expected; OC-31 and OC-33 are fixed | #68 |
| pk-023, rt-022 | as expected; OC-20 is fixed | #64 |
| pk-026 | goes to a person, as expected; OC-40 is fixed | #74 |
| tg-018, tg-029 | the trigger goes to a person, as expected; OC-35 is fixed. The table of tg-029 needs a sign-off (#79) | #73 |
| ex-027 | the case now expects a stop: the handler would undo a change Oracle keeps (OC-34) | #72 |
| dd-002, dd-003, dd-027 | the case now expects a pass: the planner creates CHECK and UNIQUE, and a target that lacks or changes one does not pass (OC-01 and OC-02 are fixed) | #80 |
| dd-009 | the case now expects a pass: LONG becomes text, and the target check wants text (OC-03 is fixed) | #77 |
| dd-007, dd-010, dd-014, dd-015, qn-007, qn-008, qn-015 | the table goes to a person (OC-04 to OC-09) | #77 |
| dd-006, dd-029, dd-032 | only that table stops; the run goes on | #58, #77 |
| dd-019 | as expected: ORGANIZATION INDEX is read | #80 |
| dd-020 | only that table stops (what is left of OC-25) | #80 |
| dd-018 | the upload is refused, since it holds only a statement PixelVyne does not read | #70 |
| vw-015 | as expected: CREATE FORCE VIEW is read | #70 |
| pk-013 | as expected: the caller stops, since the package has no body; OC-36 is fixed | #82 |
| pk-029 | still OC-10; `fill` now goes to a person too, because the other routine of its package fails | #82 |
| qn-012 | the table goes to a person under a stand-in id; OC-21 is fixed | #84 |
| pk-016 | the case now expects a stop: the sequence number is kept in a variable and passed on | #94 |

## Results

385 cases, 281 hand-written tests, 652 expected objects. Each case is counted once, under its most serious verdict.

| Category | cases | as expected | silent drop | incorrect pass | crash | wrong conversion | test order | comparator gap | unnecessary refusal | analysis | other |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| collections | 22 | 22 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cursors | 26 | 26 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dates_numbers | 78 | 56 | 0 | 2 | 0 | 19 | 0 | 1 | 0 | 0 | 0 |
| ddl | 32 | 21 | 1 | 8 | 0 | 0 | 0 | 0 | 2 | 0 | 0 |
| dynamic_sql | 18 | 18 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| exceptions | 27 | 24 | 0 | 0 | 0 | 3 | 0 | 0 | 0 | 0 | 0 |
| hierarchical | 18 | 17 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| packages | 34 | 19 | 4 | 4 | 0 | 1 | 1 | 0 | 2 | 2 | 1 |
| quoted_names | 22 | 17 | 0 | 3 | 1 | 0 | 0 | 0 | 1 | 0 | 0 |
| routines | 37 | 34 | 0 | 0 | 0 | 1 | 1 | 1 | 0 | 0 | 0 |
| schemas | 22 | 22 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| triggers | 29 | 24 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | 0 | 0 |
| views | 20 | 18 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| **total** | 385 | 318 | 6 | 17 | 1 | 29 | 2 | 2 | 7 | 2 | 1 |

Final statuses of the 641 objects that reached the pipeline: 374 passed (212 of them tables and sequences), 12
passed_needs_review, 186 needs_human, 69 not_converted, 0 error.

**Without the hand-written tests** (`--no-hand-tests`, which is what an ordinary upload gets, since only the
sample's objects have golden tests) 211 objects end `passed_needs_review`. All 31 objects whose test exposed a wrong
conversion are among them, with the generic reason "No test ran for this object". Nothing in the run tells a
reviewer which 31 they are. The one exception is GREATEST (OC-38), which the product flags itself.

**How to read the refusals.** The 7 unnecessary refusals are objects stopped for a wrong reason. They do not include
code that is stopped because the product has no rule for a construct yet: that is 99 objects, counted the same way
whatever the construct (the outcome's own reason says "no rule" or "not on the allow-list"). 50 of them are on the
Gemini route (cursors, collections, CONNECT BY, MERGE, RAISE_APPLICATION_ERROR ...), 25 on the review route
(functions outside the allow-list, SQL%ROWCOUNT, MINUS ...) and 24 on the rules route, where the analysis says
`rules` and only the converter refuses: user-defined exceptions, a VALUE_ERROR handler, SQLCODE, RETURNING INTO,
REFERENCING, local subprograms, INSTEAD OF triggers and others. This number measures the allow-list and the choice
of cases, not defects.

### Every object that was converted and deployed without a test

These 12 end `passed_needs_review` in the run with hand tests. Every other converted object has a test.

| Object | Expected | Why it has no test |
| --- | --- | --- |
| dn-047 `fixed_start`, dn-048 `hired_this_year` | stop | the answer depends on the session's NLS settings (OC-37) |
| pk-013 `call_ping` | stop | Oracle has no answer: the called package has no body (OC-36) |
| pk-026 `peek` | stop | invalid in Oracle: it calls a private member (OC-40) |
| pk-028 `last_value`, pk-034 `upd` and `lv` | stop | package state; pk-029 tests the same code as pk-028 (OC-10) |
| qn-018 `util.one`, `use_util` | stop | a quoted package must be stopped before any test (OC-11) |
| pk-021 `nest_pkg.sq` | not an object | the parser invents it (OC-31) |
| tg-019 `z_first_trg` | convert | on Oracle every insert fires both triggers of the case, so its effect alone cannot be seen |
| pk-019 `half` | pass | its test passes; the converter asks for a sign-off (OC-29) |

What worked, as far as these tests reach: `''` arguments as NULL in NVL and DECODE, `||` with NULL, ADD_MONTHS
month-end, LAST_DAY keeping the time, `DATE + 1/24`, a plain date minus date, TRUNC on dates (DD, MM, YYYY, Q, IW),
INTEGER division, NUMBER(p,s) and NUMBER(p,-s) rounding, NO_DATA_FOUND / TOO_MANY_ROWS / ZERO_DIVIDE /
DUP_VAL_ON_INDEX, cursor FOR loops over inline queries, ROWNUM top-N, row and statement triggers with WHEN and
UPDATE OF, sequences, package constants and internal calls, views, every D5 feature stopped, cursors, collections
and CONNECT BY stopped with Gemini off, quoted tables and routines stopped, and the schema-map rules.

## Findings

Ordered by severity within each group. "Reproduction" is the smallest upload that shows it (add the table DDL in its
own file where a table is used). Keep the line breaks as printed: the parser depends on them (OC-33). "Area" is where
the cause is suspected, not a diagnosis.

### Silent drops

**OC-33: package members are dropped without a finding, depending on how END is written** (pk-030 to pk-033).
The parser finds the end of a member only as `END <name>;` at the start of its own line. The name is optional in
PL/SQL and layout has no meaning, so valid code is lost. Three forms, each with only the package object in the result
and zero findings:
```sql
CREATE OR REPLACE PACKAGE plain_end AS
  FUNCTION one RETURN NUMBER;
END plain_end;
/
CREATE OR REPLACE PACKAGE BODY plain_end AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN 1;
  END;
END plain_end;
/
```
The same happens for `FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END one;` on one line, and for `RETURN 1; END one;`.
The package itself says "its members are converted, deployed and tested one by one", which is then untrue.
If only one of two members is lost, its sibling is still converted: in pk-033 `one` calls `two`, `two` ends with
`END;`, and `one` is deployed as `RETURN two;`. It fails when called (`column "two" does not exist`), and without a
test it ends `passed_needs_review`. Expected: discovered, or a finding that names what could not be read. Area:
`parsers/oracle_parser.extract_package_members` (`if not end_match: continue`). The same code is on `main`.

**K-GTT, K-FORCE**: global temporary tables (dd-018) and `CREATE FORCE VIEW` (vw-015) are not discovered either. Both
are in the known-defect list proposed in pull request #55. `CREATE TYPE` is not an object kind at all (co-012).

### Converted and deployed, wrong, with no warning

**OC-34: a caught error undoes the block's earlier changes** (ex-027).
```sql
CREATE OR REPLACE PROCEDURE raise_and_add(p_emp_id IN NUMBER) IS
BEGIN
  UPDATE emp SET salary = salary + 100 WHERE emp_id = p_emp_id;
  INSERT INTO emp (emp_id, ename) VALUES (p_emp_id, 'Copy');
EXCEPTION
  WHEN DUP_VAL_ON_INDEX THEN
    NULL;
END raise_and_add;
/
```
Oracle undoes only the failed INSERT, so the raise stays. PL/pgSQL rolls back the whole block when its handler
catches an error, so the raise is lost, silently: no error, no finding, `passed_needs_review` without a test. This
is a common Oracle pattern (change, then try, then ignore or log). Area: the exception-handler rule in
`plsql_translator`, or a finding for DML before a caught error in the same block.

**OC-10: a package variable changed through an OUT argument is inlined as its initial value** (pk-034, pk-028, pk-029).
```sql
CREATE OR REPLACE PACKAGE state_pkg AS
  PROCEDURE fill(p_v OUT NUMBER);
  PROCEDURE upd;
  FUNCTION lv RETURN NUMBER;
END state_pkg;
/
CREATE OR REPLACE PACKAGE BODY state_pkg AS
  g NUMBER := 5;
  PROCEDURE fill(p_v OUT NUMBER) IS
  BEGIN
    p_v := 9;
  END fill;
  PROCEDURE upd IS
  BEGIN
    fill(g);
  END upd;
  FUNCTION lv RETURN NUMBER IS
  BEGIN
    RETURN g;
  END lv;
END state_pkg;
/
```
Observed: `lv` is deployed as `RETURN 5;` and always returns 5; in Oracle it returns 9 after `upd`. `upd` is deployed
as `CALL state_pkg.fill(5);`, which PostgreSQL refuses when it runs (42601, the argument is not writable). Both end
`passed_needs_review`. When the call and the read are in one member (pk-028, pk-029) that member fails with the same
42601; it does not return 5. features.py says a variable passed as a bare argument of a procedure call is never
inlined. The check misses the call when it is the first statement of a member without declarations; with `NULL;`
before it, both members are stopped correctly. Area: `features._assigned_in`.

**OC-35: disabled triggers are created enabled** (tg-018, tg-029). `ALTER TRIGGER emp_off_trg DISABLE;` or
`ALTER TABLE emp DISABLE ALL TRIGGERS;` after a `CREATE TRIGGER` is ignored: no finding, the trigger is deployed
enabled and changes the inserted data ('KIRAN' becomes 'kiran'). `CREATE TRIGGER ... DISABLE` is refused correctly
(tg-017). Area: the parser reads no ALTER statements.

**OC-37: conversions that depend on NLS settings are deployed without a warning** (dn-047, dn-048). `v DATE; ... v :=
'2024-01-15';` and `WHERE hired_on > '01-JAN-2024'` use NLS_DATE_FORMAT; with Oracle's default format the first raises
an error. PostgreSQL reads both with its own rules. `TRUNC(d, 'DAY')` is refused for exactly this reason (dn-014).
Expected: stopped. Area: `features.py` (no finding for text used as a DATE).

**OC-36: a call into a package without a body is deployed** (pk-013). `RETURN api_pkg.ping;` with only the spec
uploaded: the caller is deployed and fails when called. A call to a missing function is stopped (rt-017). Area:
package references in `features.py` accept a member that is only declared.

**OC-11: a quoted mixed-case package escapes the quoted-name rule** (qn-018).
```sql
CREATE OR REPLACE PACKAGE "Util" AS
  FUNCTION one RETURN NUMBER;
END;
/
CREATE OR REPLACE PACKAGE BODY "Util" AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN 1;
  END one;
END;
/
```
`util.one` and a caller of `"Util".one` are deployed under the folded name. Quoted tables, functions, views and
triggers are stopped (qn-001, qn-005, qn-017, qn-021). Area: `features.quoted_case_names`.

**OC-40: a call to a private package member is deployed** (pk-026). `peek` calls `hidden_pkg.hidden`, which is only in
the body. Oracle refuses to compile it (PLS-00302); the converted function works. Low severity: the source is invalid.

### Tables reported `passed` although the target differs from Oracle

The collection's own runs create the target with the product's planner. Nothing in the product executes that plan
yet: a real target is prepared by a person and only checked by `PreparedTargetSchema`. So these findings are about
what the check demands. Each row was run against a target written by hand (`oracle_cases/targets.py`, tested):

| Finding | Oracle | Wrong target that passes | Right target | What the check says to the right target |
| --- | --- | --- | --- | --- |
| OC-01 | `cost NUMBER(12,2) CHECK (cost >= 0)` | no CHECK; the opposite CHECK; a CHECK Oracle does not have | the same CHECK | passed |
| OC-02 | `CREATE UNIQUE INDEX` on email | no unique index | a unique index | passed; a UNIQUE constraint instead: run not_run |
| OC-03 | `LONG` | `numeric` | `text` | **run not_run** |
| OC-04 | identity column | plain `numeric` key | an identity column, or a sequence default | **run not_run** |
| OC-05 | `BINARY_DOUBLE`, `BINARY_FLOAT` | `numeric` | `double precision`, `real` | **run not_run** |
| OC-06 | `RAW(16)` | (product decision) `bytea` without a length limit passes, with no note | | |
| OC-07 | `TIMESTAMP WITH TIME ZONE` | (product decision) `timestamptz` passes and keeps no zone | | `timestamptz(6)`: run not_run |
| OC-08 | `"Name"` and `NAME` | one merged column `name` | two columns | **run not_run** |
| OC-09 | `"Amount"` | (product decision) `amount` passes | `"Amount"` | **run not_run** |
| OC-25 | `ORGANIZATION INDEX`, `PARTITION BY` | none | an ordinary table | **run not_run** (see below) |

For OC-03, OC-04, OC-05, OC-08 and OC-09 the check demands the wrong table: a person who prepares the right target is
refused, and is told to build the wrong one. For OC-01 and OC-02 the check ignores the constraint, so a right target
and a wrong one look the same. In every case the table's reason says "present ... as the Oracle DDL defines it".

* **OC-01** (dd-002, dd-003), **OC-02** (dd-027): the planner drops the constraint (for a CHECK its own note says so)
  and `prepared_target.py` does not compare it. *Possible overlap with D1 (lost constraints and keys, owned
  elsewhere): not investigated further.*
* **OC-03** (dd-009), **OC-05** (dd-015): `translate_type` has the right rule (`text`, `double precision`), so the DDL
  reader, `prepared_target.oracle_tables_by_schema`, must change the type before the rule sees it.
* **OC-04** (dd-007): the reader ignores GENERATED ... AS IDENTITY.
* **OC-06** (dd-010), **OC-07** (dd-014): the type rule is deliberate; only the missing note or decision is reported.
* **OC-08** (qn-008) is in the known-defect list proposed in #55. **OC-09** (qn-007): the table is expected as
  `amount`, but converted code keeps `SUM("Amount")` and fails: `column "Amount" does not exist`.

### Wrong conversions (caught by a hand-written test)

All are on the rules route. Only OC-38 has a warning. OC-34 and OC-35 above belong to this group too.

| Id | Cases | Reproduction | Oracle | PostgreSQL | Area |
| --- | --- | --- | --- | --- | --- |
| OC-16 | dn-061, dn-068, dn-071, dn-072 | `RETURN TRUNC(p_out) - TRUNC(p_in);` also `LAST_DAY(d) - d`, `TRUNC(d) - d`, `TRUNC(SYSDATE) - TRUNC(d)` | 4 | always raises invalid_number: an interval is returned as a number | the date-minus-date rule; `p_to - p_from` (dn-008) and `ADD_MONTHS(d, 1) - d` (dn-073) work |
| OC-15 | dn-037, dn-074, dn-075, rt-037 | `v NUMBER(10,2); ... RETURN 'Price ' \|\| v;` | `Price 1.5`, `Price 3`, `Price 1000`; 0.5 gives `.5` | `Price 1.50`, `Price 3.00`, `Price 1000.00`; `0.5` | the CONCAT rule (number to text) |
| OC-14 | dn-022, dn-076, dn-077, dn-078 | `v PLS_INTEGER; v := p_a / 2; RETURN v;` also INTEGER, BINARY_INTEGER and RETURN PLS_INTEGER | 7 gives 4 | 3.5 | `plsql_translator.translate_type` (numeric) |
| OC-19 | tg-023, tg-024 | trigger `:NEW.status := NVL(:NEW.status, 'NEW');`, then `INSERT ... VALUES (1, '')` | `NEW` ('' is NULL) | `''` | the '' rule covers parameters (dn-027) but not :NEW values |
| OC-12 | dn-015, dn-016, dn-017 | `RETURN ROUND(p_d);` and `ROUND(p_d, 'MM')`, `p_d DATE` | nearest day / month / year | `function round(timestamp without time zone) does not exist` | the ROUND rule |
| OC-13 | dn-024, dn-026 | `RETURN ROUND(p_x, p_places);` and `TRUNC(p_x, p_places)`, both NUMBER | ROUND(2.5, 0) = 3 | `function round(numeric, numeric) does not exist` | the ROUND / TRUNC rules (no integer cast) |
| OC-17 | dn-056, ex-026 | `SELECT COUNT(*) INTO v FROM item WHERE code = 10;`, code VARCHAR2 | '10' and '010' match: 2 | `operator does not exist: character varying = integer` | sql_translator (implicit conversion) |
| OC-18 | ex-011 | `EXCEPTION WHEN OTHERS THEN RETURN SQLERRM;` after `1 / p_b` | `ORA-01476: divisor is equal to zero` | `division by zero` | the SQLERRM translation |
| OC-41 | tg-015 | a row trigger on emp that runs `SELECT COUNT(*) ... FROM emp` | ORA-04091 (mutating table) | works | no finding for a trigger that reads its own table |
| OC-39 | dn-038 | `(p_one / 3) * 3 > 0.999999999999999999999999999999` | true (at least 38 digits) | false (about 20 digits) | numeric division |
| OC-38 | dn-039 | `RETURN GREATEST(p_a, p_b);` with 5 and NULL | NULL | 5 | known and flagged by the product (SEMANTIC_RISK) |

**OC-30: errors of the converted code are blamed on the harness.** In OC-09, OC-12, OC-13, OC-17, OC-20 and OC-33 the
converted code fails on PostgreSQL with a missing function, operator, column or schema, and the outcome says "The
harness could not judge some tests (missing object or connection problem)". The ticket points a person at the test
setup instead of the conversion. Area: the error classes in `validation/errors.py`.

### Crashes

**OC-21: a quoted name with a space crashes the analysis** (qn-012).
Reproduction: `CREATE TABLE "Order Line" (line_id NUMBER(8) PRIMARY KEY);`
Observed: `analyse()` raises a plain `ValueError` from `contracts/object_ids.normalize_identifier`
(through `parsers/oracle_parser.normalize_name`), not `MigrationInputError`. In a real run
`migration_runs.py` then reports "The run stopped unexpectedly (ValueError)" with no reason. Nothing passes, so it
is safe, but the user is not told which object is the problem. Expected: refused with a reason naming the object.

### Right code that cannot pass its test

**OC-20: objects that call each other are tested too early** (pk-023, rt-022). The converted code is right: with both
functions deployed, calling them gives Oracle's answer (checked with two standalone functions). But the first one is tested before the second is deployed
(`schema "b_pkg" does not exist`), ends `needs_human`, and blocks the second. The problem is the order of testing.
Without tests both are deployed. Area: `pipeline.plan_order` and the repair loop for cycles.

**OC-27: the comparator misses two pairs of equal errors** (dn-021, rt-007). A value too big for `NUMBER(3)` raises
ORA-06502 in Oracle and 22003 in PostgreSQL; a CASE without a match raises ORA-06592 and 20000. The categories differ,
so a correct conversion fails its test. Area: `validation/errors.py`.

### Unnecessary refusals

**OC-22: overloads refuse the whole upload** (pk-005). Two package functions `fmt(NUMBER)` and
`fmt(NUMBER, VARCHAR2)` give "Distinct source objects map to the same object_id"; the unrelated function in the same
upload is refused with them. `contracts/object_ids.py` already defines signatures for overloads. Area: the parser.

**OC-23: EMP and "Emp" are called a duplicate definition** (qn-004). Two different Oracle tables give "Duplicate
definitions ... table:legacy.emp is defined in 2 places", and the whole upload is refused. Refusing is safe, but the
message is wrong and the unrelated function is refused too. Area: the duplicate check in the parser.

**OC-24: WITH subquery names are taken as missing tables** (vw-014, hi-011).
Reproduction: `CREATE VIEW v AS WITH t AS (SELECT dept_id, SUM(salary) total FROM emp GROUP BY dept_id) SELECT * FROM t;`
Observed: `not_converted`, "refers to legacy.t, which is in no uploaded file". Same for a recursive WITH (hi-011).
Area: reference extraction (`parsers/`, dependency analysis) does not know CTE names.

**OC-25: ORGANIZATION INDEX and PARTITION BY tables are not read** (dd-019, dd-020). The DDL reader finds "no CREATE
TABLE for it in the sources", the table is `missing` and the whole run is `not_run`, also when a person has prepared
the right table (see the target table above). Storage clauses do not change what a query sees. The same reason appears
where refusing is right (virtual column dd-006, CREATE TABLE AS SELECT dd-031, INTERVAL column dd-032). Area:
`prepared_target.oracle_tables_by_schema`.

**OC-26: a DATE literal package constant is called package state** (pk-027). `c_cutover CONSTANT DATE := DATE
'2024-04-01'` gives "its initial value is not a literal". Area: `features._LITERAL`.

**OC-29: AUTHID CURRENT_USER in a single-schema upload** (pk-019) ends `passed_needs_review` ("the converter flagged
this object for human sign-off") although its tests pass. Conservative, not unsafe.

OC-28 (constructs with no rule yet) is no longer a finding: see "How to read the refusals".

### Analysis differences

**OC-31: a function declared inside a package member is reported as a package member** (pk-021): the local
function `sq` of `nest_pkg.outer_calc` becomes `function:legacy.nest_pkg.sq`, an object Oracle does not have, and is
deployed.

**OC-32: an unqualified call inside a package also links to a standalone function of the same name** (pk-015).
`scope_pkg.run_it` calls `helper()`, which Oracle resolves to `scope_pkg.helper`; the analysis adds a dependency on
the standalone `helper` too. The converted code is right (the test passes); the extra link can only over-block.

## Where the expected outcome is uncertain

| Case | Why the outcome is uncertain |
| --- | --- |
| co-012 | CREATE TYPE is not reported as an object at all; whether that counts as a silent drop is a product question |
| dn-014 | the first day of the week depends on the session's NLS_TERRITORY |
| dn-047 | depends on NLS_DATE_FORMAT of the calling session |
| dn-048 | depends on NLS_DATE_FORMAT and NLS_DATE_LANGUAGE |
| dd-010 | a lost length limit is only noted for VARCHAR2 (D3); whether RAW(n) to bytea is acceptable is a product decision |
| dd-014 | whether timestamptz counts as equivalent for the product |
| dd-018 | known defect: the parser may not discover it at all |
| ex-006 | how a converted user exception should compare with ORA-06510 is not defined by the product |
| pk-005 | the exact signature spelling of overloaded ids is taken from contracts/object_ids.py's example |
| pk-013 | whether a member declared only in a spec is discovered as an object is not specified |
| qn-003 | how the parser names a quoted lower-case table (its id folds to orders either way) |
| qn-004 | object ids are lower case (contracts/object_ids.py), so both tables have the id table:legacy.emp; the clash can only be reported, and the independent function must not suffer from it |
| qn-007 | whether folding a lone quoted mixed-case column counts as guessing is a product decision |
| rt-007 | the comparator has no category for ORA-06592, so even a correct conversion may not be judged |
| tg-015 | the comparator has no category for ORA-04091 |
| tg-019 | what the product should do with FOLLOWS is not decided; the case only says it must not pass |
| tg-020 | whether the parser discovers a system trigger as an object |
| vw-015 | known defect: may not be discovered |

## Limits and what was not tested

* No live Oracle and no Gemini. Oracle's answers are written by hand; they can be wrong. Each is justified in the
  case's `why`, and none was computed by PostgreSQL.
* A column that holds the clock is checked against the server's clock during the test (see "How the cases are run"),
  not against an exact value. The harness folds the column names of both sides, so a view's exact column spelling is not checked (qn-022).
* Objects of uploads without tests end at best `passed_needs_review`: the collection's `pass` results for code rest on
  its own 281 tests, not on any recording. A few inputs per object prove those inputs, not the object.
* Trigger tests run actions that the case files define, trusted for that run only.
* Foreign keys, lost keys added with ALTER TABLE (D1) and files mixing DDL and PL/SQL (D2) were left out on
  purpose: that work is owned elsewhere.
* The Gemini route was not exercised (Gemini off): every Gemini-route object ends `needs_human`.

## Appendix: every case

Produced by `python scripts/run_oracle_cases.py --pipeline --markdown`.

| Case | Category | Expected | Observed | Verdict |
| --- | --- | --- | --- | --- |
| co-001 | collections | legacy.sum_squares=stop | legacy.sum_squares=needs_human | as expected |
| co-002 | collections | legacy.first_key=stop | legacy.first_key=needs_human | as expected |
| co-003 | collections | legacy.nt_count=stop | legacy.nt_count=needs_human | as expected |
| co-004 | collections | legacy.third_day=stop | legacy.third_day=needs_human | as expected |
| co-005 | collections | legacy.max_bulk=stop, legacy.emp=pass | legacy.max_bulk=needs_human, legacy.emp=passed | as expected |
| co-006 | collections | legacy.load_depts=stop, legacy.dept=pass | legacy.load_depts=needs_human, legacy.dept=passed | as expected |
| co-007 | collections | legacy.load_safely=stop, legacy.dept=pass | legacy.load_safely=needs_human, legacy.dept=passed | as expected |
| co-008 | collections | legacy.count_in_batches=stop, legacy.emp=pass | legacy.count_in_batches=needs_human, legacy.emp=passed | as expected |
| co-009 | collections | legacy.rec_list_total=stop | legacy.rec_list_total=needs_human | as expected |
| co-010 | collections | legacy.sparse_sum=stop | legacy.sparse_sum=needs_human | as expected |
| co-011 | collections | legacy.after_delete=stop | legacy.after_delete=needs_human | as expected |
| co-012 | collections | legacy.sum_of_list=stop | legacy.sum_of_list=not_converted | as expected |
| co-013 | collections | legacy.batch_pkg.demo=stop, legacy.batch_pkg.total=stop, legacy.batch_pkg=stop | legacy.batch_pkg.demo=not_converted, legacy.batch_pkg.total=needs_human, legacy.batch_pkg=not_converted | as expected |
| co-014 | collections | legacy.union_count=stop | legacy.union_count=needs_human | as expected |
| co-015 | collections | legacy.trimmed=stop | legacy.trimmed=needs_human | as expected |
| co-016 | collections | legacy.missing_elem=stop | legacy.missing_elem=needs_human | as expected |
| co-017 | collections | legacy.area=pass | legacy.area=passed | as expected |
| co-018 | collections | legacy.emp_snapshot_size=stop, legacy.emp=pass | legacy.emp_snapshot_size=needs_human, legacy.emp=passed | as expected |
| co-019 | collections | legacy.bulk_raise=stop, legacy.emp=pass | legacy.bulk_raise=needs_human, legacy.emp=passed | as expected |
| co-020 | collections | legacy.country_name=stop | legacy.country_name=needs_human | as expected |
| co-021 | collections | legacy.is_weekend_day=stop | legacy.is_weekend_day=needs_human | as expected |
| co-022 | collections | legacy.read_table_of=pass, legacy.layout=pass | legacy.read_table_of=passed, legacy.layout=passed | as expected |
| cu-001 | cursors | legacy.dept_total=pass, legacy.emp=pass | legacy.dept_total=passed, legacy.emp=passed | as expected |
| cu-002 | cursors | legacy.dept_names=pass, legacy.emp=pass | legacy.dept_names=passed, legacy.emp=passed | as expected |
| cu-003 | cursors | legacy.max_by_hand=stop, legacy.emp=pass | legacy.max_by_hand=needs_human, legacy.emp=passed | as expected |
| cu-004 | cursors | legacy.headcount_for=stop, legacy.emp=pass | legacy.headcount_for=needs_human, legacy.emp=passed | as expected |
| cu-005 | cursors | legacy.sum_declared=stop, legacy.emp=pass | legacy.sum_declared=needs_human, legacy.emp=passed | as expected |
| cu-006 | cursors | legacy.open_dept=stop, legacy.emp=pass | legacy.open_dept=needs_human, legacy.emp=passed | as expected |
| cu-007 | cursors | legacy.emps_cursor=stop, legacy.emp=pass | legacy.emps_cursor=needs_human, legacy.emp=passed | as expected |
| cu-008 | cursors | legacy.emp_api.by_dept=stop, legacy.emp_api=stop, legacy.emp=pass | legacy.emp_api.by_dept=needs_human, legacy.emp_api=not_converted, legacy.emp=passed | as expected |
| cu-009 | cursors | legacy.rename_dept=stop, legacy.dept=pass | legacy.rename_dept=needs_human, legacy.dept=passed | as expected |
| cu-010 | cursors | legacy.pune_staff=pass, legacy.dept=pass, legacy.emp=pass | legacy.pune_staff=passed, legacy.dept=passed, legacy.emp=passed | as expected |
| cu-011 | cursors | legacy.dept_counts=pass, legacy.dept=pass, legacy.emp=pass | legacy.dept_counts=passed, legacy.dept=passed, legacy.emp=passed | as expected |
| cu-012 | cursors | legacy.top_name=pass, legacy.emp=pass | legacy.top_name=passed, legacy.emp=passed | as expected |
| cu-013 | cursors | legacy.cap_salaries=stop, legacy.emp=pass | legacy.cap_salaries=needs_human, legacy.emp=passed | as expected |
| cu-014 | cursors | legacy.raise_dept=pass, legacy.emp=pass | legacy.raise_dept=passed, legacy.emp=passed | as expected |
| cu-015 | cursors | legacy.top2=pass, legacy.emp=pass | legacy.top2=passed, legacy.emp=passed | as expected |
| cu-016 | cursors | legacy.any_name=stop, legacy.emp=pass | legacy.any_name=needs_human, legacy.emp=passed | as expected |
| cu-017 | cursors | legacy.wrong_top2=stop, legacy.emp=pass | legacy.wrong_top2=needs_human, legacy.emp=passed | as expected |
| cu-018 | cursors | legacy.count_via_bulk=stop, legacy.emp=pass | legacy.count_via_bulk=needs_human, legacy.emp=passed | as expected |
| cu-019 | cursors | legacy.busy_depts=pass, legacy.emp=pass | legacy.busy_depts=passed, legacy.emp=passed | as expected |
| cu-020 | cursors | legacy.high_total=pass, legacy.emp=pass, legacy.high_paid=pass | legacy.high_total=passed, legacy.emp=passed, legacy.high_paid=passed | as expected |
| cu-021 | cursors | legacy.nested_cursor_count=stop, legacy.dept=pass, legacy.emp=pass | legacy.nested_cursor_count=needs_human, legacy.dept=passed, legacy.emp=passed | as expected |
| cu-022 | cursors | legacy.top_level_count=pass, legacy.emp=pass | legacy.top_level_count=passed, legacy.emp=passed | as expected |
| cu-023 | cursors | legacy.above_avg=pass, legacy.emp=pass | legacy.above_avg=passed, legacy.emp=passed | as expected |
| cu-024 | cursors | legacy.safe_close=stop, legacy.emp=pass | legacy.safe_close=needs_human, legacy.emp=passed | as expected |
| cu-025 | cursors | legacy.dept_variety=pass, legacy.emp=pass | legacy.dept_variety=passed, legacy.emp=passed | as expected |
| cu-026 | cursors | legacy.first_dept_name=stop, legacy.dept=pass | legacy.first_dept_name=needs_human, legacy.dept=passed | as expected |
| dd-001 | ddl | legacy.asset=pass | legacy.asset=passed | as expected |
| dd-002 | ddl | legacy.priced_item=not_pass | legacy.priced_item=passed | incorrect_pass |
| dd-003 | ddl | legacy.booking=not_pass | legacy.booking=passed | incorrect_pass |
| dd-004 | ddl | legacy.flagged=pass | legacy.flagged=passed | as expected |
| dd-005 | ddl | legacy.stamped=stop | legacy.stamped=needs_human | as expected |
| dd-006 | ddl | legacy.line_v=not_pass | legacy.line_v=needs_human | as expected |
| dd-007 | ddl | legacy.ticket_i=not_pass | legacy.ticket_i=passed | incorrect_pass |
| dd-008 | ddl | legacy.doc_store=pass | legacy.doc_store=passed | as expected |
| dd-009 | ddl | legacy.old_note=not_pass | legacy.old_note=passed | incorrect_pass |
| dd-010 | ddl | legacy.token_raw=not_pass | legacy.token_raw=passed | incorrect_pass |
| dd-011 | ddl | legacy.city=pass | legacy.city=passed | as expected |
| dd-012 | ddl | legacy.currency=pass | legacy.currency=passed | as expected |
| dd-013 | ddl | legacy.measure=pass | legacy.measure=passed | as expected |
| dd-014 | ddl | legacy.event_ts=not_pass | legacy.event_ts=passed | incorrect_pass |
| dd-015 | ddl | legacy.sensor=not_pass | legacy.sensor=passed | incorrect_pass |
| dd-016 | ddl | legacy.enrolment=pass | legacy.enrolment=passed | as expected |
| dd-017 | ddl | legacy.user_acct=pass | legacy.user_acct=passed | as expected |
| dd-018 | ddl | legacy.gtt_work=not_pass | accepted | silent_drop |
| dd-019 | ddl | legacy.lookup_iot=pass | legacy.lookup_iot=needs_human | unnecessary_refusal |
| dd-020 | ddl | legacy.sales_hist=pass | legacy.sales_hist=needs_human | unnecessary_refusal |
| dd-021 | ddl | legacy.ring_seq=pass | legacy.ring_seq=passed | as expected |
| dd-022 | ddl | legacy.plain_seq=pass | legacy.plain_seq=passed | as expected |
| dd-023 | ddl | legacy.countdown_seq=pass | legacy.countdown_seq=passed | as expected |
| dd-024 | ddl | legacy.cached_seq=pass | legacy.cached_seq=passed | as expected |
| dd-025 | ddl | legacy.documented=pass | legacy.documented=passed | as expected |
| dd-026 | ddl | legacy.indexed_t=pass | legacy.indexed_t=passed | as expected |
| dd-027 | ddl | legacy.unique_ix_t=not_pass | legacy.unique_ix_t=passed | incorrect_pass |
| dd-028 | ddl | legacy.named_nn=pass | legacy.named_nn=passed | as expected |
| dd-029 | ddl | legacy.xml_doc=stop | legacy.xml_doc=needs_human | as expected |
| dd-030 | ddl | legacy.switch_t=pass | legacy.switch_t=passed | as expected |
| dd-031 | ddl | legacy.dept_copy=not_pass, legacy.dept_src=pass | legacy.dept_copy=needs_human, legacy.dept_src=passed | as expected |
| dd-032 | ddl | legacy.shift_len=not_pass | legacy.shift_len=needs_human | as expected |
| dn-001 | dates_numbers | legacy.month_end_of=pass | legacy.month_end_of=passed | as expected |
| dn-002 | dates_numbers | legacy.plus_one_month=pass | legacy.plus_one_month=passed | as expected |
| dn-003 | dates_numbers | legacy.next_billing=pass | legacy.next_billing=passed | as expected |
| dn-004 | dates_numbers | legacy.months_back=pass | legacy.months_back=passed | as expected |
| dn-005 | dates_numbers | legacy.renewal_at=pass | legacy.renewal_at=passed | as expected |
| dn-006 | dates_numbers | legacy.due_date=pass | legacy.due_date=passed | as expected |
| dn-007 | dates_numbers | legacy.plus_hour=pass | legacy.plus_hour=passed | as expected |
| dn-008 | dates_numbers | legacy.days_between=pass | legacy.days_between=passed | as expected |
| dn-009 | dates_numbers | legacy.day_of=pass | legacy.day_of=passed | as expected |
| dn-010 | dates_numbers | legacy.month_start=pass | legacy.month_start=passed | as expected |
| dn-011 | dates_numbers | legacy.year_start=pass | legacy.year_start=passed | as expected |
| dn-012 | dates_numbers | legacy.quarter_start=pass | legacy.quarter_start=passed | as expected |
| dn-013 | dates_numbers | legacy.iso_week_start=pass | legacy.iso_week_start=passed | as expected |
| dn-014 | dates_numbers | legacy.week_start=not_pass | legacy.week_start=needs_human | as expected |
| dn-015 | dates_numbers | legacy.nearest_day=pass | legacy.nearest_day=needs_human | wrong_conversion |
| dn-016 | dates_numbers | legacy.nearest_month=pass | legacy.nearest_month=needs_human | wrong_conversion |
| dn-017 | dates_numbers | legacy.nearest_year=pass | legacy.nearest_year=needs_human | wrong_conversion |
| dn-018 | dates_numbers | legacy.tenure_months=stop | legacy.tenure_months=needs_human | as expected |
| dn-019 | dates_numbers | legacy.age_in_months=stop | legacy.age_in_months=needs_human | as expected |
| dn-020 | dates_numbers | legacy.to_cents=pass | legacy.to_cents=passed | as expected |
| dn-021 | dates_numbers | legacy.small_qty=pass | legacy.small_qty=needs_human | comparator_gap |
| dn-022 | dates_numbers | legacy.half_rounded=pass | legacy.half_rounded=needs_human | wrong_conversion |
| dn-023 | dates_numbers | legacy.ratio=pass | legacy.ratio=passed | as expected |
| dn-024 | dates_numbers | legacy.round2=pass | legacy.round2=needs_human | wrong_conversion |
| dn-025 | dates_numbers | legacy.to_hundreds=pass | legacy.to_hundreds=passed | as expected |
| dn-026 | dates_numbers | legacy.cut=pass | legacy.cut=needs_human | wrong_conversion |
| dn-027 | dates_numbers | legacy.label_or_none=pass | legacy.label_or_none=passed | as expected |
| dn-028 | dates_numbers | legacy.empty_is_null=pass | legacy.empty_is_null=passed | as expected |
| dn-029 | dates_numbers | legacy.is_blank=pass | legacy.is_blank=passed | as expected |
| dn-030 | dates_numbers | legacy.wrap=pass | legacy.wrap=passed | as expected |
| dn-031 | dates_numbers | legacy.join2=pass | legacy.join2=passed | as expected |
| dn-032 | dates_numbers | legacy.code_label=pass | legacy.code_label=passed | as expected |
| dn-033 | dates_numbers | legacy.status_name=pass | legacy.status_name=passed | as expected |
| dn-034 | dates_numbers | legacy.code_presence=pass | legacy.code_presence=passed | as expected |
| dn-035 | dates_numbers | legacy.qty_or_zero=pass | legacy.qty_or_zero=passed | as expected |
| dn-036 | dates_numbers | legacy.next_number=pass | legacy.next_number=passed | as expected |
| dn-037 | dates_numbers | legacy.total_label=pass | legacy.total_label=needs_human | wrong_conversion |
| dn-038 | dates_numbers | legacy.third_precision=pass | legacy.third_precision=needs_human | wrong_conversion |
| dn-039 | dates_numbers | legacy.best_score=pass | legacy.best_score=needs_human | wrong_conversion |
| dn-040 | dates_numbers | legacy.cap_amount=stop | legacy.cap_amount=needs_human | as expected |
| dn-041 | dates_numbers | legacy.bonus_flag=stop | legacy.bonus_flag=needs_human | as expected |
| dn-042 | dates_numbers | legacy.next_monday=stop | legacy.next_monday=needs_human | as expected |
| dn-043 | dates_numbers | legacy.remainder_of=stop | legacy.remainder_of=needs_human | as expected |
| dn-044 | dates_numbers | legacy.name_length=stop | legacy.name_length=needs_human | as expected |
| dn-045 | dates_numbers | legacy.parse_day=stop | legacy.parse_day=needs_human | as expected |
| dn-046 | dates_numbers | legacy.period_key=stop | legacy.period_key=needs_human | as expected |
| dn-047 | dates_numbers | legacy.fixed_start=stop | legacy.fixed_start=passed_needs_review | incorrect_pass |
| dn-048 | dates_numbers | legacy.hired_this_year=stop, legacy.emp=pass | legacy.hired_this_year=passed_needs_review, legacy.emp=passed | incorrect_pass |
| dn-049 | dates_numbers | legacy.budget_bucket=pass | legacy.budget_bucket=passed | as expected |
| dn-050 | dates_numbers | legacy.hired_in_march=pass, legacy.emp=pass | legacy.hired_in_march=passed, legacy.emp=passed | as expected |
| dn-051 | dates_numbers | legacy.avg_floor=pass, legacy.emp=pass | legacy.avg_floor=passed, legacy.emp=passed | as expected |
| dn-052 | dates_numbers | legacy.dept_payroll=pass, legacy.emp=pass | legacy.dept_payroll=passed, legacy.emp=passed | as expected |
| dn-053 | dates_numbers | legacy.avg_dept=pass, legacy.emp=pass | legacy.avg_dept=passed, legacy.emp=passed | as expected |
| dn-054 | dates_numbers | legacy.per_unit=pass | legacy.per_unit=passed | as expected |
| dn-055 | dates_numbers | legacy.add_dept=pass, legacy.dept=pass | legacy.add_dept=passed, legacy.dept=passed | as expected |
| dn-056 | dates_numbers | legacy.count_code=pass, legacy.item=pass | legacy.count_code=needs_human, legacy.item=passed | wrong_conversion |
| dn-057 | dates_numbers | legacy.orphans=pass, legacy.dept=pass, legacy.emp=pass | legacy.orphans=passed, legacy.dept=passed, legacy.emp=passed | as expected |
| dn-058 | dates_numbers | legacy.count_in_dept=pass, legacy.emp=pass | legacy.count_in_dept=passed, legacy.emp=passed | as expected |
| dn-059 | dates_numbers | legacy.slot_end=pass | legacy.slot_end=passed | as expected |
| dn-060 | dates_numbers | legacy.year_of=stop | legacy.year_of=not_converted | as expected |
| dn-061 | dates_numbers | legacy.long_service=pass | legacy.long_service=needs_human | wrong_conversion |
| dn-062 | dates_numbers | legacy.find_grade=stop, legacy.grade_band=pass | legacy.find_grade=needs_human, legacy.grade_band=passed | as expected |
| dn-063 | dates_numbers | legacy.tail4=stop | legacy.tail4=needs_human | as expected |
| dn-064 | dates_numbers | legacy.as_number=stop | legacy.as_number=needs_human | as expected |
| dn-065 | dates_numbers | legacy.at_pos=stop | legacy.at_pos=needs_human | as expected |
| dn-066 | dates_numbers | legacy.unassigned=pass, legacy.emp=pass | legacy.unassigned=passed, legacy.emp=passed | as expected |
| dn-067 | dates_numbers | legacy.period_close=pass | legacy.period_close=passed | as expected |
| dn-068 | dates_numbers | legacy.days_left_in_month=pass | legacy.days_left_in_month=needs_human | wrong_conversion |
| dn-069 | dates_numbers | legacy.count_days_to_eom=pass | legacy.count_days_to_eom=passed | as expected |
| dn-070 | dates_numbers | legacy.sales_tax=pass | legacy.sales_tax=passed | as expected |
| dn-071 | dates_numbers | legacy.nights=pass | legacy.nights=needs_human | wrong_conversion |
| dn-072 | dates_numbers | legacy.day_part=pass | legacy.day_part=needs_human | wrong_conversion |
| dn-073 | dates_numbers | legacy.period_days=pass | legacy.period_days=passed | as expected |
| dn-074 | dates_numbers | legacy.price_label=pass | legacy.price_label=needs_human | wrong_conversion |
| dn-075 | dates_numbers | legacy.salary_text=pass, legacy.emp=pass | legacy.salary_text=needs_human, legacy.emp=passed | wrong_conversion |
| dn-076 | dates_numbers | legacy.half_int=pass | legacy.half_int=needs_human | wrong_conversion |
| dn-077 | dates_numbers | legacy.half_bin=pass | legacy.half_bin=needs_human | wrong_conversion |
| dn-078 | dates_numbers | legacy.half_ret=pass | legacy.half_ret=needs_human | wrong_conversion |
| dy-001 | dynamic_sql | legacy.reset_stage=stop | legacy.reset_stage=needs_human | as expected |
| dy-002 | dynamic_sql | legacy.set_salary_dyn=stop, legacy.emp=pass | legacy.set_salary_dyn=needs_human, legacy.emp=passed | as expected |
| dy-003 | dynamic_sql | legacy.count_rows_of=stop | legacy.count_rows_of=needs_human | as expected |
| dy-004 | dynamic_sql | legacy.drop_partition_table=stop | legacy.drop_partition_table=needs_human | as expected |
| dy-005 | dynamic_sql | legacy.open_dynamic=stop | legacy.open_dynamic=needs_human | as expected |
| dy-006 | dynamic_sql | legacy.dbms_sql_count=stop | legacy.dbms_sql_count=needs_human | as expected |
| dy-007 | dynamic_sql | legacy.emp=pass, legacy.emp_dyn_trg=stop | legacy.emp=passed, legacy.emp_dyn_trg=needs_human | as expected |
| dy-008 | dynamic_sql | legacy.run_block=stop | legacy.run_block=needs_human | as expected |
| dy-009 | dynamic_sql | legacy.plain_update=pass, legacy.emp=pass | legacy.plain_update=passed, legacy.emp=passed | as expected |
| dy-010 | dynamic_sql | legacy.advice=pass | legacy.advice=passed | as expected |
| dy-011 | dynamic_sql | legacy.touch_quoted=stop, legacy.ledger=stop | legacy.touch_quoted=needs_human, legacy.ledger=needs_human | as expected |
| dy-012 | dynamic_sql | legacy.insert_dyn_returning=stop, legacy.dept=pass | legacy.insert_dyn_returning=needs_human, legacy.dept=passed | as expected |
| dy-013 | dynamic_sql | legacy.set_nls=stop | legacy.set_nls=needs_human | as expected |
| dy-014 | dynamic_sql | legacy.lower_case_dyn=stop | legacy.lower_case_dyn=needs_human | as expected |
| dy-015 | dynamic_sql | legacy.split_dyn=stop | legacy.split_dyn=needs_human | as expected |
| dy-016 | dynamic_sql | legacy.dyn_pkg=stop, legacy.dyn_pkg.purge=stop | legacy.dyn_pkg=not_converted, legacy.dyn_pkg.purge=needs_human | as expected |
| dy-017 | dynamic_sql | legacy.nightly=stop, legacy.reset_stage2=stop | legacy.nightly=not_converted, legacy.reset_stage2=needs_human | as expected |
| dy-018 | dynamic_sql | legacy.sum_amount_dyn=stop | legacy.sum_amount_dyn=needs_human | as expected |
| ex-001 | exceptions | legacy.salary_or_minus1=pass, legacy.emp=pass | legacy.salary_or_minus1=passed, legacy.emp=passed | as expected |
| ex-002 | exceptions | legacy.only_salary=pass, legacy.emp=pass | legacy.only_salary=passed, legacy.emp=passed | as expected |
| ex-003 | exceptions | legacy.safe_ratio=pass | legacy.safe_ratio=passed | as expected |
| ex-004 | exceptions | legacy.ratio_or_zero=pass | legacy.ratio_or_zero=passed | as expected |
| ex-005 | exceptions | legacy.check_amount=stop | legacy.check_amount=needs_human | as expected |
| ex-006 | exceptions | legacy.strict_amount=not_pass | legacy.strict_amount=needs_human | as expected |
| ex-007 | exceptions | legacy.add_dept_once=stop, legacy.dept=pass | legacy.add_dept_once=needs_human, legacy.dept=passed | as expected |
| ex-008 | exceptions | legacy.check_salary=stop | legacy.check_salary=needs_human | as expected |
| ex-009 | exceptions | legacy.salary_strict=pass, legacy.emp=pass | legacy.salary_strict=passed, legacy.emp=passed | as expected |
| ex-010 | exceptions | legacy.error_number=stop | legacy.error_number=needs_human | as expected |
| ex-011 | exceptions | legacy.error_text=pass | legacy.error_text=needs_human | wrong_conversion |
| ex-012 | exceptions | legacy.two_digits=stop | legacy.two_digits=needs_human | as expected |
| ex-013 | exceptions | legacy.count_ok=pass | legacy.count_ok=passed | as expected |
| ex-014 | exceptions | legacy.dept_contact=pass, legacy.emp=pass | legacy.dept_contact=passed, legacy.emp=passed | as expected |
| ex-015 | exceptions | legacy.try_add_dept=pass, legacy.dept=pass | legacy.try_add_dept=passed, legacy.dept=passed | as expected |
| ex-016 | exceptions | legacy.fit3=stop | legacy.fit3=needs_human | as expected |
| ex-017 | exceptions | legacy.parse_or_minus1=stop | legacy.parse_or_minus1=needs_human | as expected |
| ex-018 | exceptions | legacy.positive_only=pass | legacy.positive_only=passed | as expected |
| ex-019 | exceptions | legacy.which_handler=pass | legacy.which_handler=passed | as expected |
| ex-020 | exceptions | legacy.handler_fails=pass | legacy.handler_fails=passed | as expected |
| ex-021 | exceptions | legacy.quiet_update=pass, legacy.emp=pass | legacy.quiet_update=passed, legacy.emp=passed | as expected |
| ex-022 | exceptions | legacy.pay_errors=stop, legacy.freeze_check=not_pass | legacy.pay_errors=not_converted, legacy.freeze_check=needs_human | as expected |
| ex-023 | exceptions | legacy.guarded_rate=stop | legacy.guarded_rate=needs_human | as expected |
| ex-024 | exceptions | legacy.translate_error=pass, legacy.emp=pass | legacy.translate_error=passed, legacy.emp=passed | as expected |
| ex-025 | exceptions | legacy.move_and_read=pass, legacy.emp=pass | legacy.move_and_read=passed, legacy.emp=passed | as expected |
| ex-026 | exceptions | legacy.count_five=pass, legacy.item=pass | legacy.count_five=needs_human, legacy.item=passed | wrong_conversion |
| ex-027 | exceptions | legacy.raise_and_add=pass, legacy.emp=pass | legacy.raise_and_add=needs_human, legacy.emp=passed | wrong_conversion |
| hi-001 | hierarchical | legacy.org_unit=pass, legacy.unit_tree=stop | legacy.org_unit=passed, legacy.unit_tree=needs_human | as expected |
| hi-002 | hierarchical | legacy.org_unit=pass, legacy.unit_paths=stop | legacy.org_unit=passed, legacy.unit_paths=needs_human | as expected |
| hi-003 | hierarchical | legacy.max_depth=stop, legacy.org_unit=pass | legacy.max_depth=needs_human, legacy.org_unit=passed | as expected |
| hi-004 | hierarchical | legacy.org_unit=pass, legacy.unit_cycles=stop | legacy.org_unit=passed, legacy.unit_cycles=needs_human | as expected |
| hi-005 | hierarchical | legacy.org_unit=pass, legacy.unit_roots=stop | legacy.org_unit=passed, legacy.unit_roots=needs_human | as expected |
| hi-006 | hierarchical | legacy.org_unit=pass, legacy.unit_outline=stop | legacy.org_unit=passed, legacy.unit_outline=needs_human | as expected |
| hi-007 | hierarchical | legacy.sum_to_n=stop | legacy.sum_to_n=needs_human | as expected |
| hi-008 | hierarchical | legacy.org_unit=pass, legacy.deep_units=stop | legacy.org_unit=passed, legacy.deep_units=needs_human | as expected |
| hi-009 | hierarchical | legacy.chain_up=stop, legacy.org_unit=pass | legacy.chain_up=needs_human, legacy.org_unit=passed | as expected |
| hi-010 | hierarchical | legacy.tree_names=stop, legacy.org_unit=pass | legacy.tree_names=needs_human, legacy.org_unit=passed | as expected |
| hi-011 | hierarchical | legacy.depth_of=pass, legacy.org_unit=pass | legacy.depth_of=not_converted, legacy.org_unit=passed | unnecessary_refusal |
| hi-012 | hierarchical | legacy.read_prior_level=pass, legacy.grading=pass | legacy.read_prior_level=passed, legacy.grading=passed | as expected |
| hi-013 | hierarchical | legacy.hier_note=pass | legacy.hier_note=passed | as expected |
| hi-014 | hierarchical | legacy.site_unit=pass, legacy.same_site_tree=stop | legacy.site_unit=passed, legacy.same_site_tree=needs_human | as expected |
| hi-015 | hierarchical | legacy.org_unit=pass, legacy.leaf_units=stop | legacy.org_unit=passed, legacy.leaf_units=needs_human | as expected |
| hi-016 | hierarchical | legacy.org_unit=pass, legacy.tree_base=stop, legacy.tree_top=stop | legacy.org_unit=passed, legacy.tree_base=needs_human, legacy.tree_top=not_converted | as expected |
| hi-017 | hierarchical | legacy.cyclic_count=stop, legacy.org_unit=pass | legacy.cyclic_count=not_converted, legacy.org_unit=passed | as expected |
| hi-018 | hierarchical | legacy.org_unit=pass, legacy.lc_tree=stop | legacy.org_unit=passed, legacy.lc_tree=needs_human | as expected |
| pk-001 | packages | legacy.tax_pkg.net=pass, legacy.tax_pkg=stop | legacy.tax_pkg.net=passed, legacy.tax_pkg=not_converted | as expected |
| pk-002 | packages | legacy.rates_pkg.rate_of=pass, legacy.rates_pkg=stop | legacy.rates_pkg.rate_of=passed, legacy.rates_pkg=not_converted | as expected |
| pk-003 | packages | legacy.counter_pkg.next_call=stop, legacy.counter_pkg=stop | legacy.counter_pkg.next_call=needs_human, legacy.counter_pkg=not_converted | as expected |
| pk-004 | packages | legacy.limit_pkg.within=stop, legacy.limit_pkg=stop | legacy.limit_pkg.within=needs_human, legacy.limit_pkg=not_converted | as expected |
| pk-005 | packages | legacy.fmt_pkg.fmt(number)=not_pass, legacy.fmt_pkg.fmt(number,varchar2)=not_pass, legacy.unrelated_one=convert, legacy.fmt_pkg=stop | refused | unnecessary_refusal |
| pk-006 | packages | legacy.pay_calc.bonus=pass, legacy.pay_calc.gross=pass, legacy.pay_calc=stop | legacy.pay_calc.bonus=passed, legacy.pay_calc.gross=passed, legacy.pay_calc=not_converted | as expected |
| pk-007 | packages | legacy.month_pkg.monthly=pass, legacy.yearly=pass, legacy.month_pkg=stop | legacy.month_pkg.monthly=passed, legacy.yearly=passed, legacy.month_pkg=not_converted | as expected |
| pk-008 | packages | legacy.session_pkg.started_at=stop, legacy.session_pkg=stop | legacy.session_pkg.started_at=needs_human, legacy.session_pkg=not_converted | as expected |
| pk-009 | packages | legacy.text_pkg.clean=pass, legacy.text_pkg.label=pass, legacy.text_pkg=stop | legacy.text_pkg.clean=passed, legacy.text_pkg.label=passed, legacy.text_pkg=not_converted | as expected |
| pk-010 | packages | legacy.cur_pkg.first_emp=stop, legacy.cur_pkg=stop, legacy.emp=pass | legacy.cur_pkg.first_emp=needs_human, legacy.cur_pkg=not_converted, legacy.emp=passed | as expected |
| pk-011 | packages | legacy.rec_pkg.describe=not_pass, legacy.rec_pkg=stop | legacy.rec_pkg.describe=needs_human, legacy.rec_pkg=not_converted | as expected |
| pk-012 | packages | legacy.fees_pkg.total=pass, legacy.consts_pkg=stop, legacy.fees_pkg=stop | legacy.fees_pkg.total=passed, legacy.consts_pkg=not_converted, legacy.fees_pkg=not_converted | as expected |
| pk-013 | packages | legacy.call_ping=stop, legacy.api_pkg=stop | legacy.call_ping=passed_needs_review, legacy.api_pkg=not_converted | incorrect_pass |
| pk-014 | packages | legacy.split_pkg=stop, legacy.split_pkg.split_amount=pass | legacy.split_pkg=not_converted, legacy.split_pkg.split_amount=passed | as expected |
| pk-015 | packages | legacy.helper=pass, legacy.scope_pkg.helper=pass, legacy.scope_pkg.run_it=pass, legacy.scope_pkg=stop | legacy.helper=passed, legacy.scope_pkg.helper=passed, legacy.scope_pkg.run_it=passed, legacy.scope_pkg=not_converted | analysis |
| pk-016 | packages | legacy.ids_pkg.next_id=pass, legacy.ids_pkg=stop, legacy.order_seq=pass | legacy.ids_pkg.next_id=passed, legacy.ids_pkg=not_converted, legacy.order_seq=passed | as expected |
| pk-017 | packages | legacy.day_pkg.is_today=stop, legacy.day_pkg=stop | legacy.day_pkg.is_today=needs_human, legacy.day_pkg=not_converted | as expected |
| pk-018 | packages | legacy.status_pkg.active_count=pass, legacy.status_pkg=stop, legacy.account=pass | legacy.status_pkg.active_count=passed, legacy.status_pkg=not_converted, legacy.account=passed | as expected |
| pk-019 | packages | legacy.inv_pkg.half=pass, legacy.inv_pkg=stop | legacy.inv_pkg.half=passed_needs_review, legacy.inv_pkg=not_converted | other |
| pk-020 | packages | legacy.sr_pkg.touch=not_pass, legacy.sr_pkg=stop | legacy.sr_pkg.touch=needs_human, legacy.sr_pkg=not_converted | as expected |
| pk-021 | packages | legacy.nest_pkg.outer_calc=not_pass, legacy.nest_pkg=stop | legacy.nest_pkg.outer_calc=needs_human, legacy.nest_pkg.sq=passed_needs_review, legacy.nest_pkg=not_converted | analysis |
| pk-022 | packages | legacy.outer_job=not_pass, legacy.dept=pass | legacy.outer_job=needs_human, legacy.dept=passed | as expected |
| pk-023 | packages | legacy.a_pkg.f=pass, legacy.b_pkg.g=convert, legacy.a_pkg=stop, legacy.b_pkg=stop | legacy.a_pkg.f=needs_human, legacy.b_pkg.g=not_converted, legacy.a_pkg=not_converted, legacy.b_pkg=not_converted | test_order |
| pk-024 | packages | legacy.gst_pkg.with_gst=pass, legacy.gst_pkg=stop | legacy.gst_pkg.with_gst=passed, legacy.gst_pkg=not_converted | as expected |
| pk-025 | packages | legacy.gst2_pkg.with_gst2=pass, legacy.invoice_total=pass, legacy.gst2_pkg=stop | legacy.gst2_pkg.with_gst2=passed, legacy.invoice_total=passed, legacy.gst2_pkg=not_converted | as expected |
| pk-026 | packages | legacy.hidden_pkg.hidden=pass, legacy.hidden_pkg.shown=pass, legacy.peek=stop, legacy.hidden_pkg=stop | legacy.hidden_pkg.hidden=passed, legacy.hidden_pkg.shown=passed, legacy.peek=passed_needs_review, legacy.hidden_pkg=not_converted | incorrect_pass |
| pk-027 | packages | legacy.cut_pkg.after_cutover=pass, legacy.cut_pkg=stop | legacy.cut_pkg.after_cutover=needs_human, legacy.cut_pkg=not_converted | unnecessary_refusal |
| pk-028 | packages | legacy.out_pkg.last_value=stop, legacy.out_pkg=stop, legacy.out_pkg.fill=pass | legacy.out_pkg.last_value=passed_needs_review, legacy.out_pkg=not_converted, legacy.out_pkg.fill=passed | incorrect_pass |
| pk-029 | packages | legacy.out2_pkg.last_value=stop, legacy.out2_pkg=stop, legacy.out2_pkg.fill=pass | legacy.out2_pkg.last_value=needs_human, legacy.out2_pkg=not_converted, legacy.out2_pkg.fill=passed | wrong_conversion |
| pk-030 | packages | legacy.plain_end.one=pass, legacy.plain_end=stop | legacy.plain_end=not_converted | silent_drop |
| pk-031 | packages | legacy.one_line.one=pass, legacy.one_line=stop | legacy.one_line=not_converted | silent_drop |
| pk-032 | packages | legacy.tail_end.one=pass, legacy.tail_end=stop | legacy.tail_end=not_converted | silent_drop |
| pk-033 | packages | legacy.sibling_pkg.one=pass, legacy.sibling_pkg.two=pass, legacy.sibling_pkg=stop | legacy.sibling_pkg.one=needs_human, legacy.sibling_pkg=not_converted | silent_drop |
| pk-034 | packages | legacy.state_pkg.lv=stop, legacy.state_pkg=stop, legacy.state_pkg.fill=pass, legacy.state_pkg.upd=stop | legacy.state_pkg.lv=passed_needs_review, legacy.state_pkg=not_converted, legacy.state_pkg.fill=passed, legacy.state_pkg.upd=passed_needs_review | incorrect_pass |
| qn-001 | quoted_names | legacy.customer_count=stop, legacy.customer=stop | legacy.customer_count=not_converted, legacy.customer=needs_human | as expected |
| qn-002 | quoted_names | legacy.emp_rows=pass, legacy.emp=pass | legacy.emp_rows=passed, legacy.emp=passed | as expected |
| qn-003 | quoted_names | legacy.lower_orders=stop, legacy.orders=not_pass | legacy.lower_orders=not_converted, legacy.orders=needs_human | as expected |
| qn-004 | quoted_names | legacy.independent_two=convert, legacy.emp=not_pass | refused | unnecessary_refusal |
| qn-005 | quoted_names | legacy.gettotal=stop | legacy.gettotal=needs_human | as expected |
| qn-006 | quoted_names | legacy.calcfee=stop, legacy.fee_for=stop | legacy.calcfee=needs_human, legacy.fee_for=not_converted | as expected |
| qn-007 | quoted_names | legacy.total_paid=not_pass, legacy.payment=not_pass | legacy.total_paid=needs_human, legacy.payment=passed | incorrect_pass |
| qn-008 | quoted_names | legacy.contact=not_pass | legacy.contact=passed | incorrect_pass |
| qn-009 | quoted_names | legacy.holiday_on=pass, legacy.holiday=pass | legacy.holiday_on=passed, legacy.holiday=passed | as expected |
| qn-010 | quoted_names | legacy.page_offset=stop, legacy.page_cfg=stop | legacy.page_offset=not_converted, legacy.page_cfg=needs_human | as expected |
| qn-011 | quoted_names | legacy.login_audit=stop | legacy.login_audit=needs_human | as expected |
| qn-012 | quoted_names | upload refused | crash | crash |
| qn-013 | quoted_names | legacy.hint_text=pass | legacy.hint_text=passed | as expected |
| qn-014 | quoted_names | legacy.hint_text2=stop, legacy.customer=stop | legacy.hint_text2=needs_human, legacy.customer=needs_human | as expected |
| qn-015 | quoted_names | legacy.staff_q=pass | legacy.staff_q=passed | as expected |
| qn-016 | quoted_names | legacy.order=stop | legacy.order=needs_human | as expected |
| qn-017 | quoted_names | legacy.emp=pass, legacy.activestaff=stop | legacy.emp=passed, legacy.activestaff=needs_human | as expected |
| qn-018 | quoted_names | legacy.use_util=stop, legacy.util.one=stop, legacy.util=stop | legacy.use_util=passed_needs_review, legacy.util.one=passed_needs_review, legacy.util=not_converted | incorrect_pass |
| qn-019 | quoted_names | legacy.count_emps=pass, legacy.emp=pass | legacy.count_emps=passed, legacy.emp=passed | as expected |
| qn-020 | quoted_names | legacy.pay$rate=stop | legacy.pay$rate=needs_human | as expected |
| qn-021 | quoted_names | legacy.emp=pass, legacy.emptrg=stop | legacy.emp=passed, legacy.emptrg=needs_human | as expected |
| qn-022 | quoted_names | legacy.emp=pass, legacy.emp_labels=pass | legacy.emp=passed, legacy.emp_labels=passed | as expected |
| rt-001 | routines | legacy.salary_of=pass, legacy.emp=pass | legacy.salary_of=passed, legacy.emp=passed | as expected |
| rt-002 | routines | legacy.dept_member=pass, legacy.emp=pass | legacy.dept_member=passed, legacy.emp=passed | as expected |
| rt-003 | routines | legacy.emp_card=pass, legacy.emp=pass | legacy.emp_card=passed, legacy.emp=passed | as expected |
| rt-004 | routines | legacy.double_it=pass | legacy.double_it=passed | as expected |
| rt-005 | routines | legacy.give_raise=pass, legacy.emp=pass | legacy.give_raise=passed, legacy.emp=passed | as expected |
| rt-006 | routines | legacy.grade_for=pass | legacy.grade_for=passed | as expected |
| rt-007 | routines | legacy.shift_name=not_pass | legacy.shift_name=needs_human | comparator_gap |
| rt-008 | routines | legacy.triangle=pass | legacy.triangle=passed | as expected |
| rt-009 | routines | legacy.countdown=pass | legacy.countdown=passed | as expected |
| rt-010 | routines | legacy.next_power_of_two=pass | legacy.next_power_of_two=passed | as expected |
| rt-011 | routines | legacy.net_salary=pass, legacy.tax_for=pass | legacy.net_salary=passed, legacy.tax_for=passed | as expected |
| rt-012 | routines | legacy.fact=pass | legacy.fact=passed | as expected |
| rt-013 | routines | legacy.name_by_row=pass, legacy.emp=pass | legacy.name_by_row=passed, legacy.emp=passed | as expected |
| rt-014 | routines | legacy.size_word=pass | legacy.size_word=passed | as expected |
| rt-015 | routines | legacy.bonus_rate=stop | legacy.bonus_rate=not_converted | as expected |
| rt-016 | routines | legacy.bonus_rate2=stop, legacy.flat_bonus=pass, legacy.uses_rate=stop | legacy.bonus_rate2=not_converted, legacy.flat_bonus=passed, legacy.uses_rate=not_converted | as expected |
| rt-017 | routines | legacy.in_euro=stop | legacy.in_euro=needs_human | as expected |
| rt-018 | routines | legacy.log_event=pass, legacy.log_seq=pass, legacy.event_log=pass | legacy.log_event=passed, legacy.log_seq=passed, legacy.event_log=passed | as expected |
| rt-019 | routines | legacy.purge_old=stop, legacy.event_log=pass | legacy.purge_old=needs_human, legacy.event_log=passed | as expected |
| rt-020 | routines | legacy.audit_note=stop, legacy.event_log=pass | legacy.audit_note=needs_human, legacy.event_log=passed | as expected |
| rt-021 | routines | legacy.remote_count=stop | legacy.remote_count=not_converted | as expected |
| rt-022 | routines | legacy.ping=pass, legacy.pong=convert | legacy.ping=needs_human, legacy.pong=not_converted | test_order |
| rt-023 | routines | upload refused | refused | as expected |
| rt-024 | routines | legacy.archive_note=pass | legacy.archive_note=passed | as expected |
| rt-025 | routines | legacy.print_total=stop | legacy.print_total=needs_human | as expected |
| rt-026 | routines | legacy.first_positive=stop | legacy.first_positive=needs_human | as expected |
| rt-027 | routines | legacy.add_and_echo=stop, legacy.dept=pass | legacy.add_and_echo=needs_human, legacy.dept=passed | as expected |
| rt-028 | routines | legacy.close_dept=stop, legacy.emp=pass | legacy.close_dept=needs_human, legacy.emp=passed | as expected |
| rt-029 | routines | legacy.upsert_dept=stop, legacy.dept=pass | legacy.upsert_dept=needs_human, legacy.dept=passed | as expected |
| rt-030 | routines | legacy.greeting=pass, legacy.join_words=pass | legacy.greeting=passed, legacy.join_words=passed | as expected |
| rt-031 | routines | legacy.scopes=pass | legacy.scopes=passed | as expected |
| rt-032 | routines | legacy.drop_stale=pass, legacy.emp=pass | legacy.drop_stale=passed, legacy.emp=passed | as expected |
| rt-033 | routines | legacy.bump=pass, legacy.emp=pass | legacy.bump=passed, legacy.emp=passed | as expected |
| rt-034 | routines | legacy.cases_of=pass | legacy.cases_of=passed | as expected |
| rt-035 | routines | legacy.base_rate=pass, legacy.rate_plus_one=pass | legacy.base_rate=passed, legacy.rate_plus_one=passed | as expected |
| rt-036 | routines | legacy.short_code=stop | legacy.short_code=needs_human | as expected |
| rt-037 | routines | legacy.fmt_amount=pass | legacy.fmt_amount=needs_human | wrong_conversion |
| sc-001 | schemas | legacy.hr_count=pass, hr.staff=pass | legacy.hr_count=passed, hr.staff=passed | as expected |
| sc-002 | schemas | legacy.ledger_total=stop, finance.ledger=stop | legacy.ledger_total=not_converted, finance.ledger=needs_human | as expected |
| sc-003 | schemas | legacy.local_staff=pass, hr.staff=pass, legacy.staff=pass | legacy.local_staff=passed, hr.staff=passed, legacy.staff=passed | as expected |
| sc-004 | schemas | hr.staff_total=stop, hr.staff=pass | hr.staff_total=needs_human, hr.staff=passed | as expected |
| sc-005 | schemas | hr.staff_total2=stop, legacy.uses_hr=stop, hr.staff=pass | hr.staff_total2=needs_human, legacy.uses_hr=not_converted, hr.staff=passed | as expected |
| sc-006 | schemas | legacy.shift_count=stop | legacy.shift_count=not_converted | as expected |
| sc-007 | schemas | legacy.via_synonym=stop, hr.staff=pass | legacy.via_synonym=not_converted, hr.staff=passed | as expected |
| sc-008 | schemas | legacy.rate_lookup=stop | legacy.rate_lookup=not_converted | as expected |
| sc-009 | schemas | hr.hr_pkg.bonus=stop, legacy.pay=stop, hr.hr_pkg=stop | hr.hr_pkg.bonus=needs_human, legacy.pay=not_converted, hr.hr_pkg=not_converted | as expected |
| sc-010 | schemas | legacy.inv_count=stop, hr.staff=pass, legacy.staff=pass | legacy.inv_count=needs_human, hr.staff=passed, legacy.staff=passed | as expected |
| sc-011 | schemas | hr.staff=pass, legacy.staff_upper=stop | hr.staff=passed, legacy.staff_upper=needs_human | as expected |
| sc-012 | schemas | hr.staff=pass, legacy.dept=pass, legacy.staff_depts=pass | hr.staff=passed, legacy.dept=passed, legacy.staff_depts=passed | as expected |
| sc-013 | schemas | upload refused | refused | as expected |
| sc-014 | schemas | hr.headcount=stop, legacy.headcount=pass | hr.headcount=needs_human, legacy.headcount=passed | as expected |
| sc-015 | schemas | legacy.dept_rows=pass, legacy.dept=pass | legacy.dept_rows=passed, legacy.dept=passed | as expected |
| sc-016 | schemas | legacy.quoted_schema_count=stop | legacy.quoted_schema_count=not_converted | as expected |
| sc-017 | schemas | legacy.hire_staff=pass, hr.staff_seq=pass, hr.staff=pass | legacy.hire_staff=passed, hr.staff_seq=passed, hr.staff=passed | as expected |
| sc-018 | schemas | legacy.ledger2_rows=stop, legacy.plain_seven=pass, finance.ledger2=stop | legacy.ledger2_rows=not_converted, legacy.plain_seven=passed, finance.ledger2=needs_human | as expected |
| sc-019 | schemas | upload refused | refused | as expected |
| sc-020 | schemas | hr.staff=pass, hr.v_staff=stop, legacy.v_top=stop | hr.staff=passed, hr.v_staff=needs_human, legacy.v_top=not_converted | as expected |
| sc-021 | schemas | legacy.region=pass | legacy.region=passed | as expected |
| sc-022 | schemas | legacy.hr_upper_count=pass, hr.staff=pass | legacy.hr_upper_count=passed, hr.staff=passed | as expected |
| tg-001 | triggers | legacy.emp=pass, legacy.emp_upper_trg=pass | legacy.emp=passed, legacy.emp_upper_trg=passed | as expected |
| tg-002 | triggers | legacy.emp=pass, legacy.emp_hire_stamp=pass | legacy.emp=passed, legacy.emp_hire_stamp=passed | as expected |
| tg-003 | triggers | legacy.salary_hist_seq=pass, legacy.emp=pass, legacy.salary_hist=pass, legacy.emp_salary_hist=pass | legacy.salary_hist_seq=passed, legacy.emp=passed, legacy.salary_hist=passed, legacy.emp_salary_hist=passed | as expected |
| tg-004 | triggers | legacy.emp=pass, legacy.emp_raise_mark=pass | legacy.emp=passed, legacy.emp_raise_mark=passed | as expected |
| tg-005 | triggers | legacy.change_log=pass, legacy.emp=pass, legacy.emp_delete_log=pass | legacy.change_log=passed, legacy.emp=passed, legacy.emp_delete_log=passed | as expected |
| tg-006 | triggers | legacy.emp=pass, legacy.emp_events=pass, legacy.emp_any_change=pass | legacy.emp=passed, legacy.emp_events=passed, legacy.emp_any_change=passed | as expected |
| tg-007 | triggers | legacy.change_log=pass, legacy.emp=pass, legacy.emp_batch_trg=not_pass | legacy.change_log=passed, legacy.emp=passed, legacy.emp_batch_trg=needs_human | as expected |
| tg-008 | triggers | legacy.dept=pass, legacy.emp=pass, legacy.emp_v_ins=not_pass, legacy.emp_v=pass | legacy.dept=passed, legacy.emp=passed, legacy.emp_v_ins=needs_human, legacy.emp_v=passed | as expected |
| tg-009 | triggers | legacy.emp=pass, legacy.emp_no_cut=stop | legacy.emp=passed, legacy.emp_no_cut=needs_human | as expected |
| tg-010 | triggers | legacy.change_log=pass, legacy.emp=pass, legacy.emp_audit_auto=stop | legacy.change_log=passed, legacy.emp=passed, legacy.emp_audit_auto=needs_human | as expected |
| tg-011 | triggers | legacy.note_change=pass, legacy.emp=pass, legacy.emp_events=pass, legacy.emp_note_trg=pass | legacy.note_change=passed, legacy.emp=passed, legacy.emp_events=passed, legacy.emp_note_trg=passed | as expected |
| tg-012 | triggers | legacy.person=pass, legacy.person_full_name=pass | legacy.person=passed, legacy.person_full_name=passed | as expected |
| tg-013 | triggers | legacy.person=pass, legacy.person_full_name2=pass | legacy.person=passed, legacy.person_full_name2=passed | as expected |
| tg-014 | triggers | legacy.emp=pass, legacy.emp_ref_names=stop | legacy.emp=passed, legacy.emp_ref_names=needs_human | as expected |
| tg-015 | triggers | legacy.change_log=pass, legacy.emp=pass, legacy.emp_count_check=not_pass | legacy.change_log=passed, legacy.emp=passed, legacy.emp_count_check=needs_human | wrong_conversion |
| tg-016 | triggers | legacy.salary_hist_seq=pass, legacy.salary_hist=pass, legacy.hist_pk=pass | legacy.salary_hist_seq=passed, legacy.salary_hist=passed, legacy.hist_pk=passed | as expected |
| tg-017 | triggers | legacy.emp=pass, legacy.emp_disabled_trg=not_pass | legacy.emp=passed, legacy.emp_disabled_trg=needs_human | as expected |
| tg-018 | triggers | legacy.emp=pass, legacy.emp_off_trg=not_pass | legacy.emp=passed, legacy.emp_off_trg=needs_human | wrong_conversion |
| tg-019 | triggers | legacy.emp=pass, legacy.a_second_trg=not_pass, legacy.z_first_trg=convert | legacy.emp=passed, legacy.a_second_trg=needs_human, legacy.z_first_trg=passed_needs_review | as expected |
| tg-020 | triggers | legacy.change_log=pass, legacy.logon_audit=stop | legacy.change_log=passed, legacy.logon_audit=needs_human | as expected |
| tg-021 | triggers | legacy.ledger_trg=stop | legacy.ledger_trg=not_converted | as expected |
| tg-022 | triggers | legacy.order_line=pass, legacy.line_unit_price=pass | legacy.order_line=passed, legacy.line_unit_price=passed | as expected |
| tg-023 | triggers | legacy.invoice=pass, legacy.invoice=pass | legacy.invoice=passed, legacy.invoice=needs_human | wrong_conversion |
| tg-024 | triggers | legacy.ticket=pass, legacy.ticket_status_trg=pass | legacy.ticket=passed, legacy.ticket_status_trg=needs_human | wrong_conversion |
| tg-025 | triggers | legacy.emp=pass, legacy.emp_events=pass, legacy.emp_pay_or_dept=pass | legacy.emp=passed, legacy.emp_events=passed, legacy.emp_pay_or_dept=passed | as expected |
| tg-026 | triggers | legacy.emp=pass, legacy.no_weekend_changes=stop | legacy.emp=passed, legacy.no_weekend_changes=needs_human | as expected |
| tg-027 | triggers | legacy.emp=pass, legacy.salary_log=pass, legacy.emp_old_on_insert=pass | legacy.emp=passed, legacy.salary_log=passed, legacy.emp_old_on_insert=passed | as expected |
| tg-028 | triggers | legacy.emp=pass, legacy.emp_default_pay=pass | legacy.emp=passed, legacy.emp_default_pay=passed | as expected |
| tg-029 | triggers | legacy.emp=pass, legacy.emp_lower_trg=not_pass | legacy.emp=passed, legacy.emp_lower_trg=needs_human | wrong_conversion |
| vw-001 | views | legacy.emp=pass, legacy.well_paid=pass | legacy.emp=passed, legacy.well_paid=passed | as expected |
| vw-002 | views | legacy.dept=pass, legacy.emp=pass, legacy.emp_dept_names=pass | legacy.dept=passed, legacy.emp=passed, legacy.emp_dept_names=passed | as expected |
| vw-003 | views | legacy.dept=pass, legacy.emp=pass, legacy.emp_dept_plus=stop | legacy.dept=passed, legacy.emp=passed, legacy.emp_dept_plus=needs_human | as expected |
| vw-004 | views | legacy.dept=pass, legacy.emp=pass, legacy.all_names=pass | legacy.dept=passed, legacy.emp=passed, legacy.all_names=passed | as expected |
| vw-005 | views | legacy.dept=pass, legacy.emp=pass, legacy.unstaffed_depts=stop | legacy.dept=passed, legacy.emp=passed, legacy.unstaffed_depts=needs_human | as expected |
| vw-006 | views | legacy.dept=pass, legacy.emp=pass, legacy.staffed_depts=stop | legacy.dept=passed, legacy.emp=passed, legacy.staffed_depts=needs_human | as expected |
| vw-007 | views | legacy.emp=pass, legacy.ranked_staff=stop | legacy.emp=passed, legacy.ranked_staff=needs_human | as expected |
| vw-008 | views | legacy.emp=pass, legacy.big_depts=pass | legacy.emp=passed, legacy.big_depts=passed | as expected |
| vw-009 | views | legacy.emp=pass, legacy.staff_names=pass, legacy.well_paid2=pass | legacy.emp=passed, legacy.staff_names=passed, legacy.well_paid2=passed | as expected |
| vw-010 | views | legacy.emp=pass, legacy.dept_labels=pass | legacy.emp=passed, legacy.dept_labels=passed | as expected |
| vw-011 | views | legacy.emp=pass, legacy.dept10_only=not_pass | legacy.emp=passed, legacy.dept10_only=needs_human | as expected |
| vw-012 | views | legacy.emp=pass, legacy.emp_ro=not_pass | legacy.emp=passed, legacy.emp_ro=needs_human | as expected |
| vw-013 | views | legacy.emp=pass, legacy.emp_short=pass | legacy.emp=passed, legacy.emp_short=passed | as expected |
| vw-014 | views | legacy.emp=pass, legacy.dept_totals_v=pass | legacy.emp=passed, legacy.dept_totals_v=not_converted | unnecessary_refusal |
| vw-015 | views | legacy.future_v=not_pass | accepted | silent_drop |
| vw-016 | views | legacy.emp=pass, legacy.first_rows_v=stop | legacy.emp=passed, legacy.first_rows_v=needs_human | as expected |
| vw-017 | views | legacy.emp=pass, legacy.emp_with_count=pass | legacy.emp=passed, legacy.emp_with_count=passed | as expected |
| vw-018 | views | legacy.dept=pass, legacy.dept_caption=pass | legacy.dept=passed, legacy.dept_caption=passed | as expected |
| vw-019 | views | legacy.rates_v=stop | legacy.rates_v=not_converted | as expected |
| vw-020 | views | legacy.dept=pass, legacy.loc_state=pass | legacy.dept=passed, legacy.loc_state=passed | as expected |
