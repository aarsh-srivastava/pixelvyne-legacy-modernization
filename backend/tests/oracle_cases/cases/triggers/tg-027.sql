-- id: tg-027
-- category: triggers
-- title: AFTER INSERT trigger reading :OLD
-- why: On INSERT every :OLD field is NULL; the trigger logs NVL(:OLD.salary, 0) = 0 for a new employee.
-- expect trigger:legacy.emp_old_on_insert: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.salary_log: pass
-- test: {"id": "tg-027-a", "object": "trigger:legacy.emp_old_on_insert", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 8, "ename": "Gita", "dept_id": null, "mgr_id": null, "salary": 100, "hired_on": null}]}, {"table": "salary_log", "inserted": [{"emp_id": 8, "old_salary": 0}]}]}, "action": "INSERT INTO emp (emp_id, ename, salary) VALUES (8, 'Gita', 100)"}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
CREATE TABLE salary_log (
  emp_id     NUMBER(6),
  old_salary NUMBER(10,2)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_old_on_insert
AFTER INSERT ON emp
FOR EACH ROW
BEGIN
  INSERT INTO salary_log (emp_id, old_salary) VALUES (:NEW.emp_id, NVL(:OLD.salary, 0));
END;
/
