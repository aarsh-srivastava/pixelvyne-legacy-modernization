-- id: vw-013
-- category: views
-- title: View with a column alias list
-- why: CREATE VIEW v (id, name) AS SELECT ...: the alias list renames the columns.
-- expect view:legacy.emp_short: pass
-- expect table:legacy.emp: pass
-- test: {"id": "vw-013-a", "object": "view:legacy.emp_short", "inputs": {}, "oracle": {"rows": [{"id": 1, "name": "Asha"}, {"id": 2, "name": "Ravi"}, {"id": 3, "name": "Meena"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE VIEW emp_short (id, name) AS
  SELECT emp_id, ename FROM emp;
