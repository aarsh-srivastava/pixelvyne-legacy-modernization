-- id: vw-004
-- category: views
-- title: UNION ALL view
-- why: UNION ALL keeps duplicates; plain SQL. Two departments plus three employees: 5 rows.
-- expect view:legacy.all_names: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- test: {"id": "vw-004-a", "object": "view:legacy.all_names", "inputs": {}, "oracle": {"rows": [{"name": "Asha"}, {"name": "Ravi"}, {"name": "Meena"}, {"name": "Sales"}, {"name": "Asha"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}], "dept": [{"dept_id": 10, "dname": "Sales", "loc": null}, {"dept_id": 20, "dname": "Asha", "loc": null}]}}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);

CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW all_names AS
  SELECT ename AS name FROM emp
  UNION ALL
  SELECT dname FROM dept;
