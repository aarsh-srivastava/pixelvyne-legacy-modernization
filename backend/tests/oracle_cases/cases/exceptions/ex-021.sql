-- id: ex-021
-- category: exceptions
-- title: WHEN OTHERS THEN NULL around an UPDATE
-- why: A failing UPDATE inside WHEN OTHERS THEN NULL: the procedure succeeds and the statement's change is undone.
-- why: A salary of 10^12 does not fit NUMBER(10,2) (ORA-01438), so nothing changes and no error is seen; 4000 is
-- why: stored.
-- expect procedure:legacy.quiet_update: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-021-a", "object": "procedure:legacy.quiet_update", "inputs": {"p_emp_id": 3, "p_salary": 4000}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 4000, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "ex-021-b", "object": "procedure:legacy.quiet_update", "inputs": {"p_emp_id": 3, "p_salary": 1000000000000}, "oracle": {"table_diffs": []}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE quiet_update(p_emp_id IN NUMBER, p_salary IN NUMBER) IS
BEGIN
  UPDATE emp SET salary = p_salary WHERE emp_id = p_emp_id;
EXCEPTION
  WHEN OTHERS THEN
    NULL;
END quiet_update;
/
