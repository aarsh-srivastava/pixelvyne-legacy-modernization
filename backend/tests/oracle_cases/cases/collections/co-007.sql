-- id: co-007
-- category: collections
-- title: FORALL with SAVE EXCEPTIONS and SQL%BULK_EXCEPTIONS
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect procedure:legacy.load_safely: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE load_safely(p_n IN NUMBER) IS
  TYPE id_list IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  ids id_list;
  e_bulk EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_bulk, -24381);
BEGIN
  FOR i IN 1 .. p_n LOOP
    ids(i) := MOD(i, 3);
  END LOOP;
  FORALL i IN 1 .. p_n SAVE EXCEPTIONS
    INSERT INTO dept (dept_id, dname) VALUES (ids(i), 'x');
EXCEPTION
  WHEN e_bulk THEN
    NULL;
END load_safely;
/
