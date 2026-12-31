-- id: ex-024
-- category: exceptions
-- title: Exception handler with a nested block re-raising a different exception
-- why: The inner block turns TOO_MANY_ROWS into ZERO_DIVIDE (by dividing by zero); the outer handler catches
-- why: ZERO_DIVIDE and returns 'converted'.
-- expect function:legacy.translate_error: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-024-a", "object": "function:legacy.translate_error", "inputs": {"p_dept": 10}, "oracle": {"return": "converted"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION translate_error(p_dept IN NUMBER) RETURN VARCHAR2 IS
  v NUMBER;
BEGIN
  BEGIN
    SELECT salary INTO v FROM emp WHERE dept_id = p_dept;
  EXCEPTION
    WHEN TOO_MANY_ROWS THEN
      v := 1 / 0;
  END;
  RETURN 'single';
EXCEPTION
  WHEN ZERO_DIVIDE THEN
    RETURN 'converted';
END translate_error;
/
