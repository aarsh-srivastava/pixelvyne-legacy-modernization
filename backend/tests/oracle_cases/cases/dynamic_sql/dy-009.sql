-- id: dy-009
-- category: dynamic_sql
-- title: The words EXECUTE IMMEDIATE only in a comment
-- why: Comments are masked before detection: the procedure has no dynamic SQL and is a plain UPDATE (rules).
-- expect procedure:legacy.plain_update: pass
-- expect table:legacy.emp: pass
-- route procedure:legacy.plain_update: rules
-- test: {"id": "dy-009-a", "object": "procedure:legacy.plain_update", "inputs": {"p_id": 3}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3901, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE plain_update(p_id IN NUMBER) IS
BEGIN
  -- earlier versions used EXECUTE IMMEDIATE here; now a static statement
  UPDATE emp SET salary = salary + 1 WHERE emp_id = p_id;
END plain_update;
/
