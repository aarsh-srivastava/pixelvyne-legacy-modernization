# Tables and data from a live Oracle: the rules

These are the rules of the code that copies tables from a throwaway Oracle. A table outside these rules is
refused before anything is created or copied, and the reason names the table and the column or constraint.
Nothing is rounded, cut or converted silently.

## Types

| Oracle | PostgreSQL | Behaviour |
| --- | --- | --- |
| `NUMBER` | `numeric` | Every Oracle value fits. PostgreSQL also accepts longer numbers. |
| `NUMBER(p)`, `NUMBER(p,s)`, 0 ≤ s ≤ p | `numeric(p,s)` | The same range. Both round a value with more than s decimals when it is written. |
| `VARCHAR2(n CHAR)` | `varchar(n)` | Both count characters. |
| `VARCHAR2(n BYTE)`, the usual default | `varchar(n)` | **Known difference:** Oracle counts bytes, so PostgreSQL accepts some longer text with characters outside ASCII. Every such column is named in the result. |
| `DATE` | `timestamp(0) without time zone` | Date and time to the second. No time zone is involved on either side. |

Refused: `NUMBER(*,s)` (also written `INTEGER`), a negative scale, a scale above the precision, and every
other type. The database's character set must be AL32UTF8.

## Structure

`schema/structure_check.py` compares Oracle's own dictionary with PostgreSQL's catalogue. It does not use
the uploaded DDL or its reader. The check of a prepared target, which does use them, runs as well and does
not replace it.

| Item | Rule |
| --- | --- |
| Columns | Same names in the same order, the type of the table above, and the same NOT NULL and default. A default must be none, a number on a number column, or a text on a text column. |
| NOT NULL | Oracle lists it as a constraint of kind CHECK. An enforced `"COL" IS NOT NULL` on a column Oracle shows as not nullable is the column's NOT NULL. Any other CHECK is a real one. |
| CHECK constraint | Refused, with its name and condition. |
| Primary, unique and foreign key | Same columns in the same order. A foreign key also has the same target and delete rule. |
| Constraint names | Not compared: they change no rule. |
| Disabled, not validated, or deferrable (which includes initially deferred) | Refused. In PostgreSQL such a state is a difference. |
| Unique key over several columns, one of them nullable | Refused: the databases disagree on which rows are duplicates. |
| Unique index that no key uses | Refused. A unique key and a unique index are not treated as the same thing. |
| Index that is not unique | Not compared: it changes speed, not rules. |
| Virtual, identity or hidden column, `DEFAULT ON NULL`, own collation | Refused. |
| Temporary, partitioned, nested, external or index-organised table | Refused. |
| Quoted name with lower-case letters | Refused. |
| Sequence | Same increment, minimum and maximum (Oracle's default maximum becomes PostgreSQL's largest) and the same next number. Descending, cycling, scalable and session sequences are refused. |

The connected schema and the upload must hold the same objects. An object that only one of them has, a kind
the parser does not know, and an object Oracle marks INVALID are each named. So are a disabled trigger, a package whose body only the
upload has, and a row policy, which could hide rows from the copy and the check alike. A package counts as one
object with its body; its members are part of its text. The only exception is the marker table
`PV_DISPOSABLE_COPY`.

**Not seen:** a redaction policy (Oracle Data Redaction), Label Security and Real Application Security. An
ordinary Oracle user cannot read their definitions, and they can change or hide what every query of that user
returns. Whoever makes the copy has to make sure that the user sees the rows as they are.

## Data

After the copy, each database is read again with new queries, in which it writes its values as text itself.
The copied values are not used. Each side has its own query and its own formats:

| Type | Oracle writes | PostgreSQL writes |
| --- | --- | --- |
| Number | `TO_CHAR(c, 'TM9', 'NLS_NUMERIC_CHARACTERS=''.,''')`: every digit, no session setting | `c::text`: every digit |
| `DATE` | `TO_CHAR(c, 'SYYYY-MM-DD HH24:MI:SS')` | `to_char(c, 'YYYY-MM-DD HH24:MI:SS')`; a fraction of a second, infinity or a year before 1 is written as "not exact" and never matches |
| `VARCHAR2` | the text itself | the text itself |

Both texts then become the same bytes:

- **Number:** plain decimal digits without an exponent or trailing zeros, so `.5`, `0.50` and `5E-1` are
  `0.5`. It is read with full precision and never as a floating-point number. NaN and infinity are refused.
- **Text:** UTF-8, unchanged. Blanks at the end count.
- **NULL:** the byte `N`. Any other value is `V`, its length in bytes, `:`, and the bytes. No text can look
  like NULL or move into the next column.
- **Empty text:** Oracle stores it as NULL, so it arrives as NULL. An empty text in PostgreSQL is a
  difference, and an empty text from the Oracle driver stops the copy.
- **Row:** the SHA-256 of its columns in Oracle's column order.
- **Table:** the number of rows, and the SHA-256 of the sorted row hashes. The order of rows does not matter,
  and a row that occurs twice counts twice.

Both numbers must be equal. All of Oracle's tables are read in one READ ONLY transaction, so they show the same
moment. Oracle and PostgreSQL do not share a transaction: only PostgreSQL's side is rolled back when
something differs, and nothing was written in Oracle.

When PostgreSQL refuses a row, the reason names the table, the kind of error and the constraint. PostgreSQL's own
message is dropped, because it quotes the row.

## The run

`PV_TARGET_PREPARATION=migrate` with `PV_ENGINE=live`, or in the shell of `scripts/migrate.py`, turns this on.
The default, `prepared`, only checks tables that somebody made before. Another word is refused, and `migrate`
without `TARGET_SCHEMA_OWNER_URL` is refused; neither falls back to the other.

1. **Checks before anything is created.** The Oracle schema is marked as a throwaway copy and is the only
   schema in the upload. Everything above has a rule. No foreign key has a delete rule (PostgreSQL runs a
   trigger that such a key fires as the owner of the table). The three roles are restricted and reach the same
   database. The target is empty: apart from PostgreSQL's own objects it holds only the two helpers in
   `pv_compat`, exactly as this version installs them. **Nothing in the target is ever dropped or emptied.**
   A second run therefore needs another empty database.
2. **One PostgreSQL transaction** as `pv_schema_owner`: tables, rows, foreign keys, next numbers, rights, and
   then every check on this page. Any error or difference rolls all of it back.
3. **Commit, then conversion** as `pv_deployer` and tests as `pv_runner`, as on a prepared target.

| Result | Meaning |
| --- | --- |
| Run `not_run`, tables `not_run` | Refused in step 1. Nothing was created. |
| Run `failed`, tables `failed` | Step 2 began and did not finish. It was rolled back. If only the answer to the commit was lost, the result says that the target has to be looked at. |
| Run page and report "outcome not known" | The worker was killed, or the answer to the commit was lost. The target may already hold the tables, rows or converted code: **look into it before another run.** Nothing is run again by itself. |
| Table `created` | Committed, and every check passed. With a known difference it needs a sign-off. |

**Sequences.** PostgreSQL goes on from Oracle's `LAST_NUMBER`, which is above every number Oracle gave out; numbers
from Oracle's cache may be skipped. The run is refused when that number is outside the range, or not above
every value in the columns the code fills with the plain `seq.NEXTVAL`. If the code or its comments name the sequence in any
other way (an expression, a variable, `CURRVAL`, a string), or the code runs dynamic SQL, a collision is not ruled out and the
sequence needs a sign-off. This says that future numbers are safe, not which ones Oracle gave out before.

**A number that the code keeps and passes on** can reach another table, where a copied row may already have it. The
object stops for a person, with everything that depends on it, on a prepared target too. It is found in: `NEXTVAL` in
a variable or a `RETURN`; any `CURRVAL`; `INSERT ALL`; an argument of a function that is not a known built-in;
`RETURNING ... INTO` in a statement with `NEXTVAL` or of a column that a trigger or a default fills in that statement; and a trigger
that reads or changes `:NEW.id` of such a column, also when the trigger gives `NEW` another name.

**A number that the code reads back from a table** (`SELECT id INTO v FROM t`) can reach another table too. That is common and
mostly harmless, so the object is converted and tested, but it and everything that depends on it ends `passed_needs_review`
at best. It is found in the select list of a query (`SELECT INTO`, a cursor, a `FOR` loop, `INSERT ... SELECT`, a subquery, `*`), in
what `UPDATE` or `MERGE` writes, in `RETURNING`, as `:OLD.id` in a trigger, and through a view. A column that is only
compared, sorted or counted does not count. Only columns that the upload shows a sequence to fill are known, and a number is
not followed from the second table into a third.

**One sequence twice in one statement** (`VALUES (s.NEXTVAL, s.NEXTVAL)`, defaults of the table included) stops the
object too: Oracle gives a row the same number each time, PostgreSQL a new one each time, and the tests leave such
columns out.

**A name that nothing explains** stops its object, with everything that depends on it. Oracle calls a function without
brackets too, so `run_it` in `v := run_it;` can be a function that is not in the upload, and PostgreSQL looks it up only when
the line runs. The name must be declared in the code, be a column in the upload, an uploaded object, or a word of the language.
It is not worked out which table a column belongs to: a missing function that is called like any uploaded column, or like something
declared elsewhere in the same object, is not found.

**SQL that is built when it runs** (`EXECUTE IMMEDIATE`, `OPEN c FOR` a string or a variable, `DBMS_SQL`,
`DBMS_UTILITY.EXEC_DDL_STATEMENT`) stops its object the same way.

**Rows and the uploaded files.** `INSERT` and other statements in the files that change rows are not converted and not run. The
rows come from Oracle's tables, and those are what is checked. A successful copy says nothing about the scripts.

**The tests afterwards** run the original code on the Oracle copy. Its changes to rows are rolled back, but
sequence numbers it draws are used up, on both databases.

**Not shown by a run:** that the code in the Oracle copy is the code that was uploaded (only the names and
kinds of objects are compared), and anything about another schema than the one migrated.

## Known limits

A `passed` object gave the same results in the tests that ran. **These cases are not covered, so `passed` does not rule them out:**

- **A sequence number read back with a query.** Code that selects such a column and does more than compare it ends
  `passed_needs_review` at best. The search is not complete: a number that a second table received from the first one is not
  followed, and a column that the upload does not show a sequence to fill is not known.
- **A trigger that renames `NEW`.** `REFERENCING NEW AS x` with `:x.n` filled from a sequence counts like `:NEW.n`, so other code
  with `RETURNING n INTO v` stops. That both could be converted, by Gemini too, would not make them equivalent.
- **SQL that is built when it runs.** The forms named above, Oracle's own packages, calls to anything that is not uploaded
  or known, and names that nothing in the upload explains (`v := run_it;`) stop the object. `DBMS_OUTPUT` is the exception: it only writes
  text, and with Gemini on code that uses it can be converted. None of this is proof that every way to run such SQL is found. A
  missing function that is called like an uploaded column, or like something declared in the same object, is not seen.
- **PostgreSQL settings** that are not checked: the list is in the next section.
- **The moment around the commit.** When the outcome is not known, neither "it failed" nor "it is safe to run again" is meant.
  Somebody has to look into the target first: it may hold everything.

**What the payroll sample shows.** The complete run on a real Oracle (31 December 2026, commit `5001f4c`) has no disabled trigger,
broken package, `IF NOT EXISTS`, `RETURNING`, `CURRVAL` or dynamic SQL. It shows that the rules for these leave the
sample alone. It does not test them against Oracle.

## PostgreSQL settings

A superuser can change how triggers and converted code run without touching a table: for the server, for all roles, a
database, a role, or a role in one database. Before every run, prepared or migrated, each connection is asked for the
value it really has, wherever that comes from. Another value than the one below refuses the run.

| Checked on every connection | Must be | Because it |
| --- | --- | --- |
| `session_replication_role` | `origin` | switches triggers and foreign keys off |
| `search_path` (not for `pv_schema_owner`) | `"$user", public` | decides which object a name means |
| `plpgsql.variable_conflict` | `error` or not set | decides what a name in PL/pgSQL means |
| `transform_null_equals`, `array_nulls` | `off`, `on` | change what NULL means |
| `standard_conforming_strings` | `on` | changes what a backslash means |
| `row_security` | `on` | changes what a row policy does |
| `check_function_bodies` | `on` | otherwise a function with a wrong body is accepted |
| `default_transaction_isolation`, `default_transaction_read_only` | `read committed`, `off` | change what a transaction sees or may write |
| `DateStyle`, `IntervalStyle`, `bytea_output` | ISO, `postgres`, `hex` | change values written as text |
| `zero_damaged_pages`, `allow_system_table_mods` | `off` | hide damaged rows, allow changes to the catalogue |
| `local_preload_libraries` | empty | loads other code into the connection |

`session_preload_libraries` is hidden from these roles, so the run is only refused when it is set for a role or the database. A
role that was given the right to change a superuser setting (`GRANT SET ON PARAMETER`) is refused too. In an empty target,
any setting made for the whole database counts as "not empty".

**Not checked, and nothing is claimed about them:**

- `session_preload_libraries` in the server's own configuration, and `shared_preload_libraries`: the roles may not read them.
  An extension loaded there can change any statement.
- `TimeZone`: it decides what the current date and time are.
- `lc_numeric`, `lc_time`, `lc_monetary` and the database's collation: they decide how `to_char` writes, and how text sorts.
- Timeouts, memory, planner and durability settings (`fsync`, `synchronous_commit`): they can stop a statement, change the
  order of rows without an ORDER BY, or lose a commit in a crash.
- Every setting that is not named here, and every change made after the check. Whoever later runs the code with another
  role or other settings has to check them again.

## The role that owns the tables

`pv_schema_owner` (`scripts/setup_target_roles.py --schema-owner`) creates and owns the tables and sequences.
It is no superuser, cannot create databases, roles, schemas or temporary tables, and belongs to no role; no
role belongs to it. It may create only in the mapped schemas. It gives `pv_deployer` SELECT, REFERENCES and
TRIGGER on each table, and `pv_runner` SELECT, INSERT, UPDATE and DELETE, plus USAGE and SELECT on each
sequence: the rights they have on a prepared target. Its URL, `TARGET_SCHEMA_OWNER_URL`, is a secret and is
masked like the other two.

The setup stops, and changes nothing, when the role could do more than that in this database: a schema outside the
map in which PUBLIC may create, an earlier grant, or an object it owns elsewhere. Settings that were made for
the role in this database are reset.

**Converted code never runs as this role, but the role alone does not ensure it.** PostgreSQL can run a trigger that
a foreign key with ON DELETE CASCADE or SET NULL fires as the owner of the table. Such keys must therefore be refused
before a table is created for this role; `schema/migrator.py` does that.

**On a prepared target the owner is the admin that made the tables, a superuser.** There the key stays and the
trigger is checked (`migration/owner_triggers.py`). Before a deployment is kept, PostgreSQL's catalogue is asked
for converted triggers that an action of a foreign key (ON DELETE or ON UPDATE with CASCADE, SET NULL or SET DEFAULT)
would run as the owner: a BEFORE trigger for an event the action causes, or any such trigger with a WHEN condition.
From PostgreSQL 18 on, AFTER triggers count as well. Such a trigger is not deployed. It goes to a person, and what
can fire it is not converted. A target that already holds one, from an earlier run, is refused before anything is
converted, with the trigger's name.
