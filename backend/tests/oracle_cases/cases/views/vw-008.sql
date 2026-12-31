-- id: vw-008
-- category: views
-- title: View with GROUP BY and HAVING
-- why: Departments with total salary above 5000: only department 10 (9200.50).
-- expect view:legacy.big_depts: pass
-- expect table:legacy.emp: pass
-- test: {"id": "vw-008-a", "object": "view:legacy.big_depts", "inputs": {}, "oracle": {"rows": [{"dept_id": 10, "total": 9200.5}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE VIEW big_depts AS
  SELECT dept_id, SUM(salary) AS total FROM emp GROUP BY dept_id HAVING SUM(salary) > 5000;
