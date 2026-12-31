-- id: ex-001
-- category: exceptions
-- title: WHEN NO_DATA_FOUND returns a marker
-- why: SELECT INTO with no row raises NO_DATA_FOUND, which the handler turns into -1.
-- expect function:legacy.salary_or_minus1: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-001-a", "object": "function:legacy.salary_or_minus1", "inputs": {"p_emp_id": 42}, "oracle": {"return": -1}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "ex-001-b", "object": "function:legacy.salary_or_minus1", "inputs": {"p_emp_id": 1}, "oracle": {"return": 5000}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION salary_or_minus1(p_emp_id IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT salary INTO v FROM emp WHERE emp_id = p_emp_id;
  RETURN v;
EXCEPTION
  WHEN NO_DATA_FOUND THEN
    RETURN -1;
END salary_or_minus1;
/
