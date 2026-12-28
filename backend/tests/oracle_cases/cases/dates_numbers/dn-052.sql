-- id: dn-052
-- category: dates_numbers
-- title: SUM over no rows is NULL; NVL makes it 0
-- why: SUM over an empty set returns NULL (one row, no NO_DATA_FOUND); NVL(SUM(..), 0) returns 0.
-- expect function:legacy.dept_payroll: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-052-a", "object": "function:legacy.dept_payroll", "inputs": {"p_dept": 99}, "oracle": {"return": 0}}
-- test: {"id": "dn-052-b", "object": "function:legacy.dept_payroll", "inputs": {"p_dept": 10}, "oracle": {"return": 2500.5}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "A", "dept_id": 10, "salary": 1000}, {"emp_id": 2, "ename": "B", "dept_id": 10, "salary": 1500.5}]}}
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
CREATE OR REPLACE FUNCTION dept_payroll(p_dept IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT NVL(SUM(salary), 0) INTO v FROM emp WHERE dept_id = p_dept;
  RETURN v;
END dept_payroll;
/
