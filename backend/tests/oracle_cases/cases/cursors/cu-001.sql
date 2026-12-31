-- id: cu-001
-- category: cursors
-- title: Cursor FOR loop over an inline SELECT
-- why: FOR r IN (SELECT ...) LOOP has a rule. Total salary of department 10 is 5000 + 4200.50 = 9200.50.
-- expect function:legacy.dept_total: pass
-- expect table:legacy.emp: pass
-- route function:legacy.dept_total: rules
-- dep: function:legacy.dept_total -> table:legacy.emp
-- test: {"id": "cu-001-a", "object": "function:legacy.dept_total", "inputs": {"p_dept": 10}, "oracle": {"return": 9200.5}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "cu-001-b", "object": "function:legacy.dept_total", "inputs": {"p_dept": 99}, "oracle": {"return": 0}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION dept_total(p_dept IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT salary FROM emp WHERE dept_id = p_dept) LOOP
    v := v + r.salary;
  END LOOP;
  RETURN v;
END dept_total;
/
