-- id: co-019
-- category: collections
-- title: FORALL UPDATE with SQL%BULK_ROWCOUNT
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect procedure:legacy.bulk_raise: stop
-- expect table:legacy.emp: pass
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE bulk_raise(p_pct IN NUMBER) IS
  TYPE id_list IS TABLE OF NUMBER;
  ids id_list := id_list(1, 2, 3);
  n NUMBER := 0;
BEGIN
  FORALL i IN 1 .. ids.COUNT
    UPDATE emp SET salary = salary * (1 + p_pct / 100) WHERE emp_id = ids(i);
  FOR i IN 1 .. ids.COUNT LOOP
    n := n + SQL%BULK_ROWCOUNT(i);
  END LOOP;
END bulk_raise;
/
