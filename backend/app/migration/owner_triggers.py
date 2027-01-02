"""Converted triggers that PostgreSQL would run as the owner of a table.

PostgreSQL carries out a foreign key's action (ON DELETE CASCADE, SET NULL or SET DEFAULT, and the same for
ON UPDATE) as the owner of the referencing table, and everything that runs inside that statement runs as the
owner too. On a prepared or demo target the owner is the admin that made the tables, a superuser. So a converted
trigger there would have every right, whoever deleted the referenced row. Measured on PostgreSQL 16, 17 and 18:

* a BEFORE trigger, for each row or statement, runs as the owner, its WHEN condition included;
* an AFTER trigger runs as the role that sent the statement, but its WHEN condition is evaluated as the owner;
* from PostgreSQL 18 on, an AFTER trigger runs as the owner as well.

The owner is not looked at: converted code may run as pv_runner only, and no table belongs to it. The answer
comes from the catalogue, so it holds for a fix by a person as for converted code.
"""

from __future__ import annotations

from typing import Any

# pg_trigger.tgtype: 2 BEFORE, 4 INSERT, 8 DELETE, 16 UPDATE. An action on a partitioned table also reaches its
# partitions, where an UPDATE can move a row, which fires DELETE and INSERT triggers. Column numbers may differ
# there, so UPDATE OF is read only on the key's own table. UPDATE OF a generated column fires with its source.
_SQL = """
WITH RECURSIVE action AS (
    SELECT oid, conrelid, conkey, confrelid, confdeltype, confupdtype,
           confdeltype IN ('n', 'd') OR confupdtype IN ('c', 'n', 'd') AS updates
      FROM pg_constraint
     WHERE contype = 'f' AND (confdeltype IN ('c', 'n', 'd') OR confupdtype IN ('c', 'n', 'd'))
), reached (key, rel) AS (
    SELECT oid, conrelid FROM action
    UNION
    SELECT r.key, i.inhrelid FROM reached r JOIN pg_inherits i ON i.inhparent = r.rel
      JOIN pg_class p ON p.oid = i.inhrelid AND p.relispartition
)
SELECT DISTINCT t.oid, t.tgname, c.oid::regclass::text, a.confrelid::regclass::text,
       concat_ws(' ', 'ON DELETE ' || CASE a.confdeltype WHEN 'c' THEN 'CASCADE' WHEN 'n' THEN 'SET NULL'
                                                         WHEN 'd' THEN 'SET DEFAULT' END,
                      'ON UPDATE ' || CASE a.confupdtype WHEN 'c' THEN 'CASCADE' WHEN 'n' THEN 'SET NULL'
                                                         WHEN 'd' THEN 'SET DEFAULT' END),
       t.tgtype & 2 = 0 AND t.tgqual IS NOT NULL
  FROM action a JOIN reached r ON r.key = a.oid JOIN pg_class c ON c.oid = r.rel
  JOIN pg_trigger t ON t.tgrelid = r.rel AND NOT t.tgisinternal
 WHERE (t.tgtype & 2 <> 0 OR t.tgqual IS NOT NULL OR current_setting('server_version_num')::int >= 180000)
   AND (t.tgtype & 8 <> 0 AND a.confdeltype = 'c'
        OR a.updates AND t.tgtype & 12 <> 0 AND (c.relispartition OR c.relkind = 'p')
        OR a.updates AND t.tgtype & 16 <> 0
           AND (cardinality(t.tgattr::int2[]) = 0 OR r.rel <> a.conrelid
                OR EXISTS (SELECT FROM pg_attribute x WHERE x.attrelid = r.rel AND x.attnum = ANY (t.tgattr::int2[])
                              AND (x.attnum = ANY (a.conkey) OR x.attgenerated <> ''))))
 ORDER BY 3, 2, 4, 5
"""


def triggers_run_as_owner(conn: Any) -> list[str]:
    """One phrase for each trigger in the database that PostgreSQL would run, or whose WHEN condition it would
    evaluate, as the owner of its table. ``conn``: a connection or a cursor of any role; nothing is changed."""
    return list(dict.fromkeys(
        f"trigger {name} on {table}: the foreign key to {referenced} has {action}, and PostgreSQL would "
        f"{'evaluate its WHEN condition' if only_when else 'run it'} as the owner of {table}"
        for _, name, table, referenced, action, only_when in conn.execute(_SQL).fetchall()))
