-- id: vw-002
-- category: views
-- title: View with an ANSI LEFT JOIN and NVL
-- why: Every employee with a department name, 'none' when the department is missing: employee 3's department 20 has
-- why: no dept row.
-- expect view:legacy.emp_dept_names: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- test: {"id": "vw-002-a", "object": "view:legacy.emp_dept_names", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "dname": "Sales"}, {"emp_id": 2, "dname": "Sales"}, {"emp_id": 3, "dname": "none"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}], "dept": [{"dept_id": 10, "dname": "Sales", "loc": null}]}, "order_by": ["emp_id"]}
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
CREATE OR REPLACE VIEW emp_dept_names AS
  SELECT e.emp_id, NVL(d.dname, 'none') AS dname
    FROM emp e LEFT JOIN dept d ON d.dept_id = e.dept_id;
