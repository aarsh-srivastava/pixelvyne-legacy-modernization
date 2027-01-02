-- id: rt-001
-- category: routines
-- title: SELECT INTO by primary key, NO_DATA_FOUND for a missing row
-- why: SELECT ... INTO raises NO_DATA_FOUND (ORA-01403) when no row matches; the function does not handle it.
-- expect function:legacy.salary_of: pass
-- expect table:legacy.emp: pass
-- route function:legacy.salary_of: rules
-- dep: function:legacy.salary_of -> table:legacy.emp
-- test: {"id": "rt-001-a", "object": "function:legacy.salary_of", "inputs": {"p_emp_id": 2}, "oracle": {"return": 4200.5}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "rt-001-b", "object": "function:legacy.salary_of", "inputs": {"p_emp_id": 99}, "oracle": {"error": {"code": "ORA-01403"}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION salary_of(p_emp_id IN NUMBER) RETURN NUMBER IS
  v_salary emp.salary%TYPE;
BEGIN
  SELECT salary INTO v_salary FROM emp WHERE emp_id = p_emp_id;
  RETURN v_salary;
END salary_of;
/
