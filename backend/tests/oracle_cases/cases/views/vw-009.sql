-- id: vw-009
-- category: views
-- title: View over a view
-- why: staff_names reads well_paid2, which reads emp: both plain SQL, a chain of dependencies.
-- expect view:legacy.well_paid2: pass
-- expect view:legacy.staff_names: pass
-- expect table:legacy.emp: pass
-- dep: view:legacy.staff_names -> view:legacy.well_paid2
-- test: {"id": "vw-009-a", "object": "view:legacy.well_paid2", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "ename": "Asha"}, {"emp_id": 2, "ename": "Ravi"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "vw-009-b", "object": "view:legacy.staff_names", "inputs": {}, "oracle": {"rows": [{"ename": "Asha"}, {"ename": "Ravi"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_base.sql
CREATE OR REPLACE VIEW well_paid2 AS
  SELECT emp_id, ename FROM emp WHERE salary >= 4000;
-- file: 03_top.sql
CREATE OR REPLACE VIEW staff_names AS
  SELECT ename FROM well_paid2;
