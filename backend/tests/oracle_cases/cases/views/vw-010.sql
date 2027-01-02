-- id: vw-010
-- category: views
-- title: View with DECODE in the select list
-- why: DECODE(dept_id, 10, 'Sales', 20, 'Ops', 'Other') per employee.
-- expect view:legacy.dept_labels: pass
-- expect table:legacy.emp: pass
-- test: {"id": "vw-010-a", "object": "view:legacy.dept_labels", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "label": "Sales"}, {"emp_id": 2, "label": "Sales"}, {"emp_id": 3, "label": "Ops"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE VIEW dept_labels AS
  SELECT emp_id, DECODE(dept_id, 10, 'Sales', 20, 'Ops', 'Other') AS label FROM emp;
