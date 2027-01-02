-- id: dy-011
-- category: dynamic_sql
-- title: Dynamic SQL naming a quoted table
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. The
-- why: string names a quoted, case-sensitive table.
-- expect procedure:legacy.touch_quoted: stop
-- expect table:legacy.ledger: stop
-- file: 01_tables.sql
CREATE TABLE "Ledger" (
  entry_id NUMBER(8) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE touch_quoted IS
BEGIN
  EXECUTE IMMEDIATE 'DELETE FROM "Ledger"';
END touch_quoted;
/
