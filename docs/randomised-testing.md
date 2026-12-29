# Randomised testing of the pipeline

A seeded generator builds valid Oracle uploads, sometimes with one or two controlled faults. Each
upload runs through the real analysis and pipeline on throwaway PostgreSQL databases, and four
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
  create everything in a valid order. Seed rows, test probes, INSERT offsets, sequences and audit rows
  each have their own id range. An INSERT reached twice in one test (seed 251, `pr18`) still repeats
  its id, on Oracle and on PostgreSQL.

Each routine gets one test. Functions are called with `p_n = 3` and procedures with `p_n = 2`. Views
are queried in `id` order. Triggers are fired by one INSERT or UPDATE on their table.

### Routine endings (off by default)

`generate(seed, routine_endings=True)` gives the same upload with each function, procedure, member and trigger
closed by `END name;` or by a plain `END;`, over several lines or on one line. The choices use random numbers of their
own, so nothing else in the upload changes, and without the flag every seed is byte for byte what it was (a test
pins seeds 1 to 560). Offline tests check that only line breaks and the optional name after `END` differ.

The flag is off because of OC-33: today the parser loses package members written that way, with no finding (122 of
seeds 1 to 300 analyse differently). A strict expected failure shows it. With the code of PR #68 (171a263), all 300
analyse the same with and without the flag. The pipeline on PostgreSQL has not been run with the flag.

### Faults

A fault breaks exactly one reference.

| Class | Variants |
| --- | --- |
| missing | a table, view, function, procedure, sequence, package member or `hr` table that is not uploaded |
| wrong | a sequence read as a table; a procedure called as a function; a function called as a procedure; a table called as a function; a table or function named in the wrong schema (`hr.tab1` when only `tab1` exists, or the reverse); a private package member called from outside its package |
| unchecked | a table named only in a dynamic SQL string (EXECUTE IMMEDIATE, `OPEN ... FOR '...'`, a dynamic UPDATE), a table read over a database link, or a table read through a synonym |

Every other reference in the upload stays valid. Oracle compiles a package body as one unit, though, so
a missing or wrong reference in one member makes its sibling members invalid too (see the question
under Findings). A fault may name a package that is created later
in the upload. This is how RZ-1 was found.

`Upload.must_not_pass()` lists the objects that must not pass:

- every object with a fault;
- every object that uses one of them, directly or transitively, through calls, reads, or the trigger
  of a table it writes;
- a package that has such a member.

This is stricter than Oracle in one way. A routine that writes a trigger's table counts as using the
trigger even when the trigger fires on another event (seed 15, `pr9`). PixelVyne blocks it too.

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
- **The target also holds a working stand-in for every uploaded view and routine that must not pass**, as
  an earlier deployment would have left. Without it, the callers of a stopped object fail on PostgreSQL
  by accident, and a pipeline that no longer blocks them looks correct.
- **The generated trigger actions count as registered rule actions** (`actions.trusted_actions`).
  This applies only inside the harness run.

## Properties

1. **`no_pass_with_bad_dependency`.** No object listed by `must_not_pass` ends `passed` or
   `passed_needs_review`.
2. **`no_crash`.** These must all hold:
   - the analysis and the run raise nothing;
   - the run is `completed`, or `not_run` with its reasons;
   - no object ends `error` because the engine failed outside the repair loop;
   - the converter does not raise (it turns its own exceptions into a `converter_error`);
   - the schema plan's own statements run on PostgreSQL.
3. **`every_object_reported`.** The run has exactly one outcome for each uploaded object, and no other.
4. **`deterministic`.** The same input run twice gives the same `MigrationRun` JSON, and the files in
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
- **With PostgreSQL:** every property on 17 seeds (1 to 12, 19, 53, 80, 117 and 144), a check that
  fault-free functions, procedures, views and triggers really pass, whole runs of four seeds in two
  processes with different `PYTHONHASHSEED` values, and the known failures below.

The file takes about 30 seconds with PostgreSQL.

Every known failure is a strict expected failure that accepts only `KnownDefect`. The test raises it
only when it sees the finding's own signature, so any other crash or assertion fails for real. Once the
defect is fixed, the test XPASSes, which also fails the suite. Then move the seed to `CI_SEEDS`.

These changes were made to a copy of the app to check that the tests notice them:

| Change to the app | First version of the tests | Now |
| --- | --- | --- |
| all transitive blocking removed | no CI seed failed (only the two RZ-2 cases) | 8 CI seeds |
| trigger-to-writer blocking removed | missed | seeds 80, 117, 144 |
| missing references treated as ready | 6 CI seeds | 8 CI seeds |
| converter raises for every object | no CI seed failed (only known seed 93) | 15 CI seeds and the pass count |
| discovered objects in `set()` order | file-order test only | also the hash-seed test |
| objects with a database link dropped | offline analysis test only | also `every_object_reported` |
| triggers dropped | offline analysis test and one known case | also 9 CI seeds |
| dynamic SQL statements dropped | seed 5 | seeds 5, 19, 53 |
| `_topological_order` without its two `sorted()` calls (either one, or both) | one known case, by chance | the direct order test |

The last one changes only the order of independent objects, so no property fails on the CI seeds. It has a test of
its own, `test_independent_objects_have_one_order_under_every_hash_seed`: an upload with 24 objects that use nothing
and 12 views of one table, and three generated seeds, are analysed in five interpreters with different
`PYTHONHASHSEED` values. Every order must be the same, and the hand-written upload's must be the expected one.

## Steps after other pull requests are merged

Do not do these earlier: the markers are strict, so the suite says when they are due.

**After #64 is merged**

1. Remove the seven markers it makes obsolete: seeds 15, 20 and 26 in `KNOWN_FAILURES`, `RZ-1` and `RZ-2` in
   `test_db_valid_uploads_do_not_crash_the_run`, and the two RZ-4 trigger tests. Keep the tests themselves, as
   ordinary tests. Seed 93 (RZ-3) stays a known failure.
2. Move seeds 15, 20 and 26 to `CI_SEEDS`.
3. Run seeds 1 to 500 again and update the findings below.

**After #68 is merged**

1. Remove the OC-33 marker of `test_the_real_analysis_finds_routines_however_they_end`.
2. Also generate routines that end in a plain `END;`, and one-line routines: turn `routine_endings` on for a second
   run of the CI seeds on PostgreSQL. Keep the runs without it, so the seeds in the findings keep their meaning.
3. Run a larger set with `scripts/fuzz_pipeline.py --routine-endings` and record what it finds.

## Findings (seeds 1 to 500, 29 Dec 2026, base 233623f)

408 of the 500 uploads had at least one fault. 19 seeds broke a property, with 26 failures. Seeds 501 to
560 gave no new cause. All 560 seeds were then run again in another process with another
`PYTHONHASHSEED`: the results were the same. The three seeds that crash have no result to compare. None
of these defects is fixed here. In a minimal check (this test file on
PR #64, `fix/fk-cycles-and-trigger-failures`, at 47042e1), RZ-1, RZ-2 and RZ-4 no longer occur and RZ-3
does. After #64 is merged, their seven strict tests will fail until the markers are removed.

| Finding | Property | Seeds |
| --- | --- | --- |
| RZ-1 | `no_crash` | 26, 35 |
| RZ-2 | `no_crash` | 20 |
| RZ-3 | `no_pass_with_bad_dependency` | 46, 48, 93, 135, 148, 200, 201, 219, 220, 265, 272, 388, 406, 423 (and 506, 507, 515, 523, 550) |
| RZ-4, false success | `no_pass_with_bad_dependency` | 15, 490 |
| RZ-4, false failure | none | 270, 458, 487 (and 504, 545) |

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
so does what uses it. This is a false success, and not only under the permissive mirror. The
demo engine passes it with its recorded answers: move the body of the sample's `get_emp_grade` into a
private member of `payroll_pkg` and call that member, and `get_emp_grade` still ends `passed`, "All
tests pass on attempt 1". Live Oracle was not checked.

**RZ-4: a trigger is tested before what it uses exists.** `run_order.in_test_order` moves a trigger
ahead of a routine that writes its table. It does not first place the views and functions that the
trigger itself uses. The trigger's test fails with "does not exist", so the trigger ends
`needs_human` and the routines that write its table are blocked. The code is valid, so this is a
false failure. The script lists such objects separately from the properties.

The same order also gives a false success. If the function that the trigger uses needs a human, that is
not known yet when the trigger is tested, so the trigger is not blocked. Where the target still holds an
earlier version of the function, the trigger and the routines that write its table pass. A fresh target
does not show this.

Two weaker spots, which are not property failures:

- A procedure called as a function (20 of 26 objects) and a function called as a procedure (7 of 10)
  are not stopped by the analysis. They reach the converter and the tests, and only PostgreSQL's
  error stops them.
- For a sequence read as a table, the finding says the upload declares "a quoted, case-sensitive
  name", although nothing is quoted. The object is correctly stopped, but the reason is wrong.

Every other fault variant was stopped before its tests ran.

**Question for Aarsh.** 65 members in 44 of the 500 seeds passed although Oracle would refuse their whole
package body, because a sibling has a missing or wrong reference (for example seeds 1, 2 and 22; the
script lists them all). PixelVyne judges each member on its own. Is that intended?

## Limits

- The grammar is small. It has no cursors, exceptions, loops, records, dates, overloads, `%TYPE`,
  package variables, unmapped schemas, routines in the second schema, or the grants
  that code using `hr` objects needs in Oracle.
- "Valid Oracle" comes from the grammar rules. No generated file was compiled on Oracle.
- The mirror cannot see a wrong conversion that runs without an error. The golden tests cover that.
- Each routine has one test with one input.
