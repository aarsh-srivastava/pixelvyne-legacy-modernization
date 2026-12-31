-- id: dd-032
-- category: ddl
-- title: INTERVAL DAY TO SECOND column
-- why: INTERVAL DAY(2) TO SECOND(0) maps to interval; without a rule the table is refused. Only this
-- why: table stops; the run goes on (#77).
-- expect table:legacy.shift_len: not_pass
-- file: 01_tables.sql
CREATE TABLE shift_len (
  shift_id NUMBER(6) PRIMARY KEY,
  length_  INTERVAL DAY(2) TO SECOND(0)
);
