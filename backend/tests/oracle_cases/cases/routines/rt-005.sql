-- id: rt-005
-- category: routines
-- title: UPDATE in a procedure, seen as a table change
-- why: A 10 percent raise of employee 2 changes salary 4200.50 to 4620.55 (4620.55 exactly) and nothing else.
-- expect procedure:legacy.give_raise: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-005-a", "object": "procedure:legacy.give_raise", "inputs": {"p_emp_id": 2, "p_pct": 10}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 2}, "before": {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, "after": {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4620.55, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE give_raise(p_emp_id IN NUMBER, p_pct IN NUMBER) IS
BEGIN
  UPDATE emp SET salary = ROUND(salary * (1 + p_pct / 100), 2) WHERE emp_id = p_emp_id;
END give_raise;
/
