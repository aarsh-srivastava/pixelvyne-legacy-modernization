-- id: co-018
-- category: collections
-- title: BULK COLLECT into a record collection with %ROWTYPE
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.emp_snapshot_size: stop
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
CREATE OR REPLACE FUNCTION emp_snapshot_size(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE emp_tab IS TABLE OF emp%ROWTYPE;
  rows_ emp_tab;
BEGIN
  SELECT * BULK COLLECT INTO rows_ FROM emp WHERE dept_id = 10;
  RETURN rows_.COUNT;
END emp_snapshot_size;
/
