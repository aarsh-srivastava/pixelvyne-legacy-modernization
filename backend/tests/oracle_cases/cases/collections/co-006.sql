-- id: co-006
-- category: collections
-- title: FORALL insert
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect procedure:legacy.load_depts: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE load_depts(p_n IN NUMBER) IS
  TYPE id_list IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  ids id_list;
BEGIN
  FOR i IN 1 .. p_n LOOP
    ids(i) := i * 10;
  END LOOP;
  FORALL i IN 1 .. p_n
    INSERT INTO dept (dept_id, dname) VALUES (ids(i), 'D' || ids(i));
END load_depts;
/
