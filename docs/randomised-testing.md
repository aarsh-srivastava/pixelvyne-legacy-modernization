# Randomised testing of the pipeline

A seeded generator builds valid Oracle uploads, sometimes with one or two controlled faults. Each
upload runs through the real analysis and pipeline on throwaway PostgreSQL databases, and three
properties are checked. The harness only finds defects. It fixes none, and it says nothing about
Oracle equivalence.

| Part | File |
| --- | --- |
| Generator (no database) | `backend/tests/randomised/generator.py` |
| Harness: target, stages, properties, shrinking | `backend/tests/randomised/harness.py` |
| CI tests: fixed seeds, known failures | `backend/tests/test_randomised_uploads.py` |
| Larger runs | `scripts/fuzz_pipeline.py` |

## Running it

From `backend/`, the CI tests run with the rest of the suite:

```bash
PV_ENV=development PV_REQUIRE_DB=1 PV_TEST_ADMIN_URL=postgresql://USER:PASSWORD@localhost:PORT/postgres \
  python -m pytest -q -p no:cacheprovider tests/test_randomised_uploads.py
```

From the repository root, a larger run looks like this:

```bash
PV_ENV=development PV_TEST_ADMIN_URL=postgresql://USER:PASSWORD@localhost:PORT/postgres \
  python scripts/fuzz_pipeline.py --seeds 1..500 --json fuzz.json
python scripts/fuzz_pipeline.py --seeds 93 --show           # print the generated files of one seed
```

Use a superuser on a throwaway PostgreSQL 16 server, the same server the suite uses. Run one suite or
fuzz run at a time on that server, because the `pv_deployer` and `pv_runner` roles are shared by the
whole server. Each run creates its own database (`pv_rz_...`) and drops it afterwards. Nothing calls
Oracle or Gemini.

For every failure the script prints the seed, the property and the cause. For the first seed of each
cause it also prints a minimised reproduction. At the end it groups the failures by cause and lists
how every faulty object ended.

## What is generated

`generate(seed)` takes all its choices from `random.Random(seed)`. It never reads the clock and never
depends on set or dict order. The same seed always gives the same files, byte for byte, and a test
checks this across two interpreters with different `PYTHONHASHSEED` values.

The grammar is small on purpose, so that every upload is valid Oracle by construction:

- **Tables.** Each table has `id NUMBER(6) PRIMARY KEY`, `amount NUMBER(10,2) NOT NULL` and
  `label VARCHAR2(30)`. Some also have `ref_id NUMBER(6) REFERENCES <earlier table> (id)`. Every key
  is inline, because D1 (lost table-level keys) is a known defect. DDL is kept in its own files,
  because D2 (mixed files) is a known defect too. Seed rows are inserted into the target.
- **Sequences** are used for INSERT ids.
- **Views** are built on tables or on views. Some are joins, and some have a function column.
- **Functions** take `(p_n IN NUMBER)` and return a NUMBER. They only read: counts and sums over
  tables and views, calls to earlier functions, and constants.
- **Procedures** INSERT and UPDATE, and call earlier procedures. Function results go through local
  variables, so no function is called inside DML on a table it reads.
- **One package** may have two or three members. Members call earlier siblings, with or without the
  package name. Sometimes the first member is private, meaning it is in the body but not in the spec.
- **Row triggers** are BEFORE (they change `:NEW.amount`) or AFTER (they write an audit row). There is
  at most one trigger per table. A trigger never reads its own table, so there is no ORA-04091. The
  table an AFTER trigger writes has no trigger and no foreign key.
- **An optional second schema** `hr`, mapped to `hr_target`, holds tables and a sequence that the
  upload schema's code reads as `hr.tab4`.
- **Layout and spelling.** Code is split over one to three files. The `hr` DDL is sometimes in a file
  of its own. Every upload is written in one style: keywords upper, all lower, or all upper.
- **Order.** Every object uses only objects created before it, so the files, read in name order,
  create everything in a valid order. Ids never collide: seed rows, test probes, INSERT offsets,
  sequences and audit rows each have their own range.

Each routine gets one test. Functions are called with `p_n = 3` and procedures with `p_n = 2`. Views
are queried in `id` order. Triggers are fired by one INSERT or UPDATE on their table.

### Faults

A fault breaks exactly one reference.

| Class | Variants |
| --- | --- |
| missing | a table, view, function, procedure, sequence, package member or `hr` table that is not uploaded |
| wrong | a sequence read as a table; a procedure called as a function; a function called as a procedure; a table called as a function; a table or function named in the wrong schema (`hr.tab1` when only `tab1` exists, or the reverse); a private package member called from outside its package |
| unchecked | a table named only in a dynamic SQL string (EXECUTE IMMEDIATE, `OPEN ... FOR '...'`, a dynamic UPDATE), a table read over a database link, or a table read through a synonym |

Outside the faulty object, the upload stays valid. A fault may name a package that is created later
in the upload. This is how RZ-1 was found.

`Upload.must_not_pass()` lists the objects that must not pass:

- every object with a fault;
- every object that uses one of them, directly or transitively, through calls, reads, or the trigger
  of a table it writes;
- a package that has such a member.

## How it runs, and what is stood in

These parts are real:

- the analysis: parser, dependency graph, readiness and routing;
- M3a's schema plan, whose statements create the target's tables and sequences;
- the prepared-target check;
- the converter, with rules only and Gemini off;
- the restricted deployer;
- the repair loop;
- the PostgreSQL side of every test, run as `pv_runner`.

This is the same setup that `tests/test_multi_schema_pipeline.py` uses for an upload.

These parts are stood in:

- **Oracle's side of each test is a permissive mirror.** If PostgreSQL ran the test without an error,
  Oracle is taken to have given exactly the same result. If PostgreSQL failed, Oracle is taken to
  have succeeded. This is the most favourable Oracle possible. Whatever PixelVyne lets through to
  validation and can run will pass. So a pass here only means "the pipeline let it through and it
  ran". It never means the object behaves like the original. Property 1 asks whether the pipeline's
  own checks stop a bad object before validation could pass it.
- **The target already holds what a missing or wrong-schema fault names.** These "shadows" are a
  table, view, sequence, function, procedure or package member. A prepared target can hold objects
  that the upload does not declare. Without the shadows, PostgreSQL would fail the object by accident
  and hide the question. Shadow views and routines are owned by `pv_deployer`, as if an earlier
  deployment had left them, because the target check refuses code that the deployer cannot replace.
- **The generated trigger actions count as registered rule actions** (`actions.trusted_actions`).
  This applies only inside the harness run.

## Properties

1. **`no_pass_with_bad_dependency`.** No object listed by `must_not_pass` ends `passed` or
   `passed_needs_review`.
2. **`no_crash`.** These must all hold:
   - the analysis and the run raise nothing;
   - the run is `completed`, or `not_run` with its reasons;
   - no object ends `error` because the engine failed outside the repair loop;
   - the schema plan's own statements run on PostgreSQL.
3. **`deterministic`.** The same input run twice gives the same `MigrationRun` JSON, and the files in
   reversed order give the same result. The comparison leaves out `started_at`, `finished_at`,
   `produced_at`, `duration_ms`, `elapsed_ms`, the repair run ids and the throwaway database's name.
   The run id is fixed per seed. For the reversed order, lists are compared as sets, because the run
   lists sources and discovered objects in upload order.

## Shrinking

`harness.shrink` makes a failing upload smaller, one step at a time, keeping each change that still
fails the same way. "The same way" means the same property and the same cause. The steps are tried in
a fixed order, so the result is deterministic:

- remove one object, together with everything that uses it;
- remove one statement;
- put all the code in one file;
- un-split the DDL;
- keep one seed row.

## CI

`test_randomised_uploads.py` has these parts:

- **Without a database:** the generator's rules on seeds 1 to 500, its coverage of every kind and
  fault variant on seeds 1 to 400, determinism across interpreters, the real analysis finding exactly
  the generated objects in any file order, the property checks, and the shrinker.
- **With PostgreSQL:** all three properties on seeds 1 to 12, a check that these seeds really pass
  clean objects and stop bad ones, and the known failures below.

Every known failure is a strict expected failure (`xfail(strict=True)`). Each one names its finding
and checks for that exact cause. A failure with any other cause fails for real. Once the defect is
fixed, the test XPASSes, which also fails the suite. Then move the seed to `CI_SEEDS`.

## Findings (seeds 1 to 500, 28 Dec 2026, base 233623f)

The 500 seeds took 1,421 seconds in ten chunks of 50 on a shared two-core machine. That includes the
shrinking. Each seed ran three times: twice as uploaded, and once with the files reversed. The three
seeds that crashed stopped at their first run, so their determinism was not checked. 408 uploads had
at least one fault. 17 seeds broke a property, with 22 failures. None of these defects is fixed here.

| Finding | Property | Seeds |
| --- | --- | --- |
| RZ-1 | `no_crash` | 26, 35 |
| RZ-2 | `no_crash` | 20 |
| RZ-3 | `no_pass_with_bad_dependency` | 46, 48, 93, 135, 148, 200, 201, 219, 220, 265, 272, 388, 406, 423 |
| RZ-4 | none (a false failure) | 270, 458, 487 |

`deterministic` held for all 497 seeds that completed.

Seed numbers belong to this version of the generator. Changing the generator changes what a seed
means, so rerun the seeds and update this table and `KNOWN_FAILURES` with it.

**RZ-1: a cycle through a package loses the whole run.** `pkg8.m10` calls `fn7`, and `fn7` uses
something the parser links to the package itself, such as the package variable `pkg8.g_limit`. The
cycle is then `fn7` and `package:pkg8`. `m10` depends on the cycle but is not in it, so it is in
neither `execution_order` nor `cycles`. `pipeline.plan_order` leaves it out, and `build_migration_run`
raises `ValueError` ("a silent skip"). The user gets no result for any object. The seeds reached this
through a missing package member. It also happens in a valid upload with no fault
(`VALID_CRASHES["RZ-1"]` in the test file).

**RZ-2: a blocker that is not a root cause loses the whole run.** Three objects in a chain are enough.
`fn5` is stopped, for example because it reads a table that is not uploaded. `fn6` calls `fn5` and is
also stopped for the same kind of reason of its own. `fn8` calls `fn6`. `fn8` is then `blocked_by`
`fn6`, which is itself `blocked_by` `fn5`. The `MigrationRun` validator refuses this ("blocked_by
names root causes only") with a `ValidationError`, so the user gets no result for any object. An
incomplete upload can easily have this shape. The list comes from `build_readiness` (`roots` in
`readiness.py`), which counts every stopped object as a root. It also happens in a valid upload with no fault, where
the reason is a synonym (`VALID_CRASHES["RZ-2"]`).

**RZ-3: a call to a private package member passes.** `fn9` calls `pkg4.m5`, which is in the package
body but not in the spec. Oracle does not compile `fn9` (PLS-00302). PixelVyne links the call as a
normal one and deploys every member as a callable function. `fn9` runs on PostgreSQL and passes, and
so does what uses it. This is a false success under the permissive mirror. With live Oracle, the
original could not run, so its test would probably fail. That was not checked.

**RZ-4: a trigger is tested before what it uses exists.** `run_order.in_test_order` moves a trigger
ahead of a routine that writes its table. It does not first place the views and functions that the
trigger itself uses. The trigger's test fails with "does not exist", so the trigger ends
`needs_human` and the routines that write its table are blocked. The code is valid, so this is a
false failure, not a false success. The script lists such objects separately from the properties.

Two weaker spots, which are not property failures:

- A procedure called as a function (19 of 26 objects) and a function called as a procedure (7 of 10)
  are not stopped by the analysis. They reach the converter and the tests, and only PostgreSQL's
  error stops them.
- For a sequence read as a table, the finding says the upload declares "a quoted, case-sensitive
  name", although nothing is quoted. The object is correctly stopped, but the reason is wrong.

Every other fault variant was stopped before its tests ran.

## Limits

- The grammar is small. It has no cursors, exceptions, loops, records, dates, overloads, `%TYPE`,
  package variables, unmapped schemas or routines in the second schema.
- "Valid Oracle" comes from the grammar rules. No generated file was compiled on Oracle.
- The mirror cannot see a wrong conversion that runs without an error. The golden tests cover that.
- Each routine has one test with one input.
