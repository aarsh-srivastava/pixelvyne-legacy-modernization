-- id: co-005
-- category: collections
-- title: BULK COLLECT INTO a collection
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.max_bulk: stop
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
CREATE OR REPLACE FUNCTION max_bulk(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE sal_list IS TABLE OF emp.salary%TYPE;
  s sal_list;
  v NUMBER := 0;
BEGIN
  SELECT salary BULK COLLECT INTO s FROM emp;
  FOR i IN 1 .. s.COUNT LOOP
    IF s(i) > v THEN
      v := s(i);
    END IF;
  END LOOP;
  RETURN v;
END max_bulk;
/
