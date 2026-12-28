-- id: ex-009
-- category: exceptions
-- title: Re-raise from a handler
-- why: The handler logs nothing and re-raises with RAISE; the caller sees the original NO_DATA_FOUND (ORA-01403).
-- expect function:legacy.salary_strict: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-009-a", "object": "function:legacy.salary_strict", "inputs": {"p_emp_id": 77}, "oracle": {"error": {"code": "ORA-01403"}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION salary_strict(p_emp_id IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT salary INTO v FROM emp WHERE emp_id = p_emp_id;
  RETURN v;
EXCEPTION
  WHEN NO_DATA_FOUND THEN
    RAISE;
END salary_strict;
/
