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
| Table `created` | Committed, and every check passed. With a known difference it needs a sign-off. |

**Sequences.** PostgreSQL goes on from Oracle's `LAST_NUMBER`, which is above every number Oracle gave out; numbers
from Oracle's cache may be skipped. The run is refused when that number is outside the range, or not above
every value in the columns the code fills with the plain `seq.NEXTVAL`. If the code or its comments name the sequence in any
other way (an expression, a variable, `CURRVAL`, a string), or the code runs dynamic SQL, a collision is not ruled out and the
sequence needs a sign-off. This says that future numbers are safe, not which ones Oracle gave out before.

**The tests afterwards** run the original code on the Oracle copy. Its changes to rows are rolled back, but
sequence numbers it draws are used up, on both databases.

**Not shown by a run:** that the code in the Oracle copy is the code that was uploaded (only the names and
kinds of objects are compared), and anything about another schema than the one migrated.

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

**Converted code never runs as this role, but the role alone does not ensure it.** PostgreSQL runs a trigger that a
foreign key with ON DELETE CASCADE or SET NULL fires as the owner of the table. Such keys must therefore be refused
before a table is created for this role; `schema/migrator.py` does that.
