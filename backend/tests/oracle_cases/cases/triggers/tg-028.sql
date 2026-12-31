-- id: tg-028
-- category: triggers
-- title: Trigger with a WHEN clause on INSERT using a constant
-- why: WHEN (NEW.salary IS NULL) gives new employees without a salary a default of 1000.
-- expect trigger:legacy.emp_default_pay: pass
-- expect table:legacy.emp: pass
-- test: {"id": "tg-028-a", "object": "trigger:legacy.emp_default_pay", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 11, "ename": "Nia", "dept_id": null, "mgr_id": null, "salary": 1000, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (11, 'Nia')"}
-- test: {"id": "tg-028-b", "object": "trigger:legacy.emp_default_pay", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 12, "ename": "Raj", "dept_id": null, "mgr_id": null, "salary": 50, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename, salary) VALUES (12, 'Raj', 50)"}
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
CREATE OR REPLACE TRIGGER emp_default_pay
BEFORE INSERT ON emp
FOR EACH ROW
WHEN (NEW.salary IS NULL)
BEGIN
  :NEW.salary := 1000;
END;
/
