-- id: dd-005
-- category: ddl
-- title: DEFAULT SYSDATE
-- why: The prepared-target check cannot compare a non-literal default and reports a mismatch (prepared_target.py);
-- why: a mismatch makes the run not_run.
-- run: not_run
-- expect table:legacy.stamped: stop
-- file: 01_tables.sql
CREATE TABLE stamped (
  stamp_id   NUMBER(8) PRIMARY KEY,
  created_on DATE DEFAULT SYSDATE
);
