-- id: vw-014
-- category: views
-- title: View with subquery factoring (WITH)
-- why: A WITH clause in the view: department totals, then those above 4000: departments 10 (9200.50).
-- expect view:legacy.dept_totals_v: pass
-- expect table:legacy.emp: pass
-- test: {"id": "vw-014-a", "object": "view:legacy.dept_totals_v", "inputs": {}, "oracle": {"rows": [{"dept_id": 10, "total": 9200.5}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE VIEW dept_totals_v AS
  WITH t AS (SELECT dept_id, SUM(salary) AS total FROM emp GROUP BY dept_id)
  SELECT dept_id, total FROM t WHERE total > 4000;
