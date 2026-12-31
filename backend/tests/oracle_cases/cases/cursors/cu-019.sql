-- id: cu-019
-- category: cursors
-- title: Cursor FOR loop with GROUP BY and HAVING
-- why: Departments with more than one employee: only 10, so the result is 1.
-- expect function:legacy.busy_depts: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-019-a", "object": "function:legacy.busy_depts", "inputs": {"p_dummy": 0}, "oracle": {"return": 1}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION busy_depts(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT dept_id, COUNT(*) AS n FROM emp GROUP BY dept_id HAVING COUNT(*) > 1) LOOP
    v := v + 1;
  END LOOP;
  RETURN v;
END busy_depts;
/
