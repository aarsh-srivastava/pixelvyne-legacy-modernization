-- id: ex-002
-- category: exceptions
-- title: WHEN TOO_MANY_ROWS
-- why: Department 10 has two employees: TOO_MANY_ROWS is handled and -2 returned.
-- expect function:legacy.only_salary: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-002-a", "object": "function:legacy.only_salary", "inputs": {"p_dept": 10}, "oracle": {"return": -2}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION only_salary(p_dept IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT salary INTO v FROM emp WHERE dept_id = p_dept;
  RETURN v;
EXCEPTION
  WHEN TOO_MANY_ROWS THEN
    RETURN -2;
END only_salary;
/
