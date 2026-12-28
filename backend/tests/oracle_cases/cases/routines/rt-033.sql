-- id: rt-033
-- category: routines
-- title: SELECT FOR UPDATE then UPDATE
-- why: Lock the row, read, write: SELECT ... FOR UPDATE has a rule. Employee 3 (3900) gets 100 more: 4000, returned
-- why: as the new salary.
-- expect function:legacy.bump: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-033-a", "object": "function:legacy.bump", "inputs": {"p_emp_id": 3}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 4000, "hired_on": null}}]}], "return": 4000}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION bump(p_emp_id IN NUMBER) RETURN NUMBER IS
  v_salary NUMBER;
BEGIN
  SELECT salary INTO v_salary FROM emp WHERE emp_id = p_emp_id FOR UPDATE;
  UPDATE emp SET salary = v_salary + 100 WHERE emp_id = p_emp_id;
  RETURN v_salary + 100;
END bump;
/
