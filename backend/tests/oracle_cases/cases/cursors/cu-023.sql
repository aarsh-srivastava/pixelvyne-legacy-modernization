-- id: cu-023
-- category: cursors
-- title: Cursor FOR loop with a correlated subquery
-- why: Employees earning more than their department's average: department 10 average 4600.25, only Asha (5000) is
-- why: above it; department 20 has only Meena (equal to her own average). Result 1.
-- expect function:legacy.above_avg: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-023-a", "object": "function:legacy.above_avg", "inputs": {"p_dummy": 0}, "oracle": {"return": 1}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION above_avg(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT e.emp_id FROM emp e WHERE e.salary > (SELECT AVG(x.salary) FROM emp x WHERE x.dept_id = e.dept_id)) LOOP
    v := v + 1;
  END LOOP;
  RETURN v;
END above_avg;
/
