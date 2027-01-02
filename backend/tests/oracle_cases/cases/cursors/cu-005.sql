-- id: cu-005
-- category: cursors
-- title: Cursor FOR loop over a declared cursor
-- why: FOR r IN c LOOP over a declared cursor still declares an explicit cursor: Gemini route.
-- expect function:legacy.sum_declared: stop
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
CREATE OR REPLACE FUNCTION sum_declared(p_dummy IN NUMBER) RETURN NUMBER IS
  CURSOR c IS SELECT salary FROM emp;
  v NUMBER := 0;
BEGIN
  FOR r IN c LOOP
    v := v + NVL(r.salary, 0);
  END LOOP;
  RETURN v;
END sum_declared;
/
