-- id: rt-002
-- category: routines
-- title: SELECT INTO that finds two rows raises TOO_MANY_ROWS
-- why: Two employees in department 10: SELECT ... INTO raises TOO_MANY_ROWS (ORA-01422).
-- expect function:legacy.dept_member: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-002-a", "object": "function:legacy.dept_member", "inputs": {"p_dept": 10}, "oracle": {"error": {"code": "ORA-01422"}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "rt-002-b", "object": "function:legacy.dept_member", "inputs": {"p_dept": 20}, "oracle": {"return": "Meena"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION dept_member(p_dept IN NUMBER) RETURN VARCHAR2 IS
  v_name VARCHAR2(40);
BEGIN
  SELECT ename INTO v_name FROM emp WHERE dept_id = p_dept;
  RETURN v_name;
END dept_member;
/
