-- id: cu-004
-- category: cursors
-- title: Parameterised explicit cursor
-- why: CURSOR c(p NUMBER) IS ... is an explicit cursor: Gemini route, not converted with Gemini off.
-- expect function:legacy.headcount_for: stop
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
CREATE OR REPLACE FUNCTION headcount_for(p_dept IN NUMBER) RETURN NUMBER IS
  CURSOR c(cp_dept NUMBER) IS SELECT emp_id FROM emp WHERE dept_id = cp_dept;
  v NUMBER := 0;
BEGIN
  FOR r IN c(p_dept) LOOP
    v := v + 1;
  END LOOP;
  RETURN v;
END headcount_for;
/
