-- id: tg-004
-- category: triggers
-- title: Row trigger with a WHEN clause
-- why: WHEN (NEW.salary > OLD.salary) fires only for raises: the trigger stamps hired_on with a fixed review date.
-- why: A raise of employee 3 sets hired_on to 2024-01-01; a cut changes only the salary.
-- expect trigger:legacy.emp_raise_mark: pass
-- expect table:legacy.emp: pass
-- test: {"id": "tg-004-a", "object": "trigger:legacy.emp_raise_mark", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 4000, "hired_on": {"$ts": "2024-01-01T00:00:00"}}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET salary = 4000 WHERE emp_id = 3"}
-- test: {"id": "tg-004-b", "object": "trigger:legacy.emp_raise_mark", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3000, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET salary = 3000 WHERE emp_id = 3"}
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
CREATE OR REPLACE TRIGGER emp_raise_mark
BEFORE UPDATE OF salary ON emp
FOR EACH ROW
WHEN (NEW.salary > OLD.salary)
BEGIN
  :NEW.hired_on := DATE '2024-01-01';
END;
/
