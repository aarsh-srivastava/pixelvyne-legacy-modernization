-- id: dd-032
-- category: ddl
-- title: INTERVAL DAY TO SECOND column
-- why: INTERVAL DAY(2) TO SECOND(0) maps to interval; without a rule the table is refused and the run does not
-- why: start.
-- run: not_run
-- expect table:legacy.shift_len: not_pass
-- file: 01_tables.sql
CREATE TABLE shift_len (
  shift_id NUMBER(6) PRIMARY KEY,
  length_  INTERVAL DAY(2) TO SECOND(0)
);
