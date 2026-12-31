-- id: co-008
-- category: collections
-- title: BULK COLLECT with LIMIT in a loop
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.count_in_batches: stop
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
CREATE OR REPLACE FUNCTION count_in_batches(p_dummy IN NUMBER) RETURN NUMBER IS
  CURSOR c IS SELECT emp_id FROM emp;
  TYPE id_list IS TABLE OF NUMBER;
  ids id_list;
  n NUMBER := 0;
BEGIN
  OPEN c;
  LOOP
    FETCH c BULK COLLECT INTO ids LIMIT 100;
    n := n + ids.COUNT;
    EXIT WHEN c%NOTFOUND;
  END LOOP;
  CLOSE c;
  RETURN n;
END count_in_batches;
/
