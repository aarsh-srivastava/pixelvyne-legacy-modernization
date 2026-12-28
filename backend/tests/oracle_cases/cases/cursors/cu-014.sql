-- id: cu-014
-- category: cursors
-- title: Inline cursor loop with an UPDATE by key
-- why: Each employee of department 20 gets 5 percent more; the loop and the UPDATE are rule constructs. Employee 3:
-- why: 3900 -> 4095.
-- expect procedure:legacy.raise_dept: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-014-a", "object": "procedure:legacy.raise_dept", "inputs": {"p_dept": 20}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 4095, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE raise_dept(p_dept IN NUMBER) IS
BEGIN
  FOR r IN (SELECT emp_id, salary FROM emp WHERE dept_id = p_dept) LOOP
    UPDATE emp SET salary = ROUND(r.salary * 1.05, 2) WHERE emp_id = r.emp_id;
  END LOOP;
END raise_dept;
/
