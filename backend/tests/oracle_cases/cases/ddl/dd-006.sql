-- id: dd-006
-- category: ddl
-- title: Virtual column
-- why: GENERATED ALWAYS AS (qty * price) VIRTUAL computes the value; a plain column would accept any value. No
-- why: rule: must not pass; a table that cannot be planned is missing, so the run does not start.
-- run: not_run
-- expect table:legacy.line_v: not_pass
-- file: 01_tables.sql
CREATE TABLE line_v (
  line_id NUMBER(8) PRIMARY KEY,
  qty     NUMBER(6),
  price   NUMBER(10,2),
  total   NUMBER(16,2) GENERATED ALWAYS AS (qty * price) VIRTUAL
);
