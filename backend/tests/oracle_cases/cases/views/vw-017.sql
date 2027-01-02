-- id: vw-017
-- category: views
-- title: View with a scalar subquery
-- why: Each employee with their department's headcount: 2, 2, 1.
-- expect view:legacy.emp_with_count: pass
-- expect table:legacy.emp: pass
-- test: {"id": "vw-017-a", "object": "view:legacy.emp_with_count", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "dept_size": 2}, {"emp_id": 2, "dept_size": 2}, {"emp_id": 3, "dept_size": 1}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE VIEW emp_with_count AS
  SELECT e.emp_id, (SELECT COUNT(*) FROM emp x WHERE x.dept_id = e.dept_id) AS dept_size FROM emp e;
