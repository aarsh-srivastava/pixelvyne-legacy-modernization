-- id: cu-020
-- category: cursors
-- title: Cursor FOR loop over a view
-- why: The loop reads a view from the upload: it depends on the view, which depends on the table. high_paid has two
-- why: rows with salary >= 4000 (5000, 4200.50); their sum is 9200.50.
-- expect function:legacy.high_total: pass
-- expect view:legacy.high_paid: pass
-- expect table:legacy.emp: pass
-- dep: function:legacy.high_total -> view:legacy.high_paid
-- dep: view:legacy.high_paid -> table:legacy.emp
-- test: {"id": "cu-020-b", "object": "view:legacy.high_paid", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "ename": "Asha", "salary": 5000}, {"emp_id": 2, "ename": "Ravi", "salary": 4200.5}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "cu-020-a", "object": "function:legacy.high_total", "inputs": {"p_dummy": 0}, "oracle": {"return": 9200.5}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_views.sql
CREATE OR REPLACE VIEW high_paid AS
  SELECT emp_id, ename, salary FROM emp WHERE salary >= 4000;
-- file: 03_code.sql
CREATE OR REPLACE FUNCTION high_total(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT salary FROM high_paid) LOOP
    v := v + r.salary;
  END LOOP;
  RETURN v;
END high_total;
/
