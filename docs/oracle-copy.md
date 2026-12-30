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
