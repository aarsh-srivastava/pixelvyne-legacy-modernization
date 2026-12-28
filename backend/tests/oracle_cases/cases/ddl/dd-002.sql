-- id: dd-002
-- category: ddl
-- title: CHECK constraint
-- why: Oracle enforces CHECK (cost >= 0); the planner does not create CHECK constraints (schema/ddl.py, noted), and
-- why: the prepared-target check does not compare them. A target that accepts negative costs is more permissive
-- why: than Oracle: the table must not be reported as passed (never drop a constraint silently).
-- expect table:legacy.priced_item: not_pass
-- file: 01_tables.sql
CREATE TABLE priced_item (
  item_id NUMBER(8)    PRIMARY KEY,
  cost    NUMBER(12,2) CHECK (cost >= 0)
);
