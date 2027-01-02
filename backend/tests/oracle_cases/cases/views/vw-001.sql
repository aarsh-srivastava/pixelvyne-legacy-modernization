-- id: vw-001
-- category: views
-- title: Simple view with a filter
-- why: A projection with a WHERE clause: plain SQL (rules). Rows with salary >= 4000: Asha and Ravi.
-- expect view:legacy.well_paid: pass
-- expect table:legacy.emp: pass
-- route view:legacy.well_paid: rules
-- dep: view:legacy.well_paid -> table:legacy.emp
-- test: {"id": "vw-001-a", "object": "view:legacy.well_paid", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "ename": "Asha"}, {"emp_id": 2, "ename": "Ravi"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "order_by": ["emp_id"]}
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
CREATE OR REPLACE VIEW well_paid AS
  SELECT emp_id, ename FROM emp WHERE salary >= 4000;
