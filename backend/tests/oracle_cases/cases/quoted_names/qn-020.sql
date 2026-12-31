-- id: qn-020
-- category: quoted_names
-- title: Quoted name with a dollar sign
-- why: "PAY$RATE" is a legal quoted (and unquoted) Oracle name with $; it is not a plain lower-case PostgreSQL
-- why: name, so the planner refuses it (D6).
-- run: not_run
-- expect table:legacy.pay$rate: stop
-- file: 01_tables.sql
CREATE TABLE "PAY$RATE" (
  rate_id NUMBER(6) PRIMARY KEY
);
