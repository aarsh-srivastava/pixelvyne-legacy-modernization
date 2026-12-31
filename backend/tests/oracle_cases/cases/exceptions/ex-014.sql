-- id: ex-014
-- category: exceptions
-- title: WHEN NO_DATA_FOUND OR TOO_MANY_ROWS
-- why: One handler for two exceptions: both a missing department and a crowded one give 'ambiguous'.
-- expect function:legacy.dept_contact: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-014-a", "object": "function:legacy.dept_contact", "inputs": {"p_dept": 10}, "oracle": {"return": "ambiguous"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "ex-014-b", "object": "function:legacy.dept_contact", "inputs": {"p_dept": 30}, "oracle": {"return": "ambiguous"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "ex-014-c", "object": "function:legacy.dept_contact", "inputs": {"p_dept": 20}, "oracle": {"return": "Meena"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION dept_contact(p_dept IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(40);
BEGIN
  SELECT ename INTO v FROM emp WHERE dept_id = p_dept;
  RETURN v;
EXCEPTION
  WHEN NO_DATA_FOUND OR TOO_MANY_ROWS THEN
    RETURN 'ambiguous';
END dept_contact;
/
