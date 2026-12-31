-- id: tg-001
-- category: triggers
-- title: BEFORE INSERT row trigger upper-cases a column
-- why: :NEW.ename := UPPER(:NEW.ename) before each inserted row: inserting 'kiran' stores 'KIRAN'.
-- expect trigger:legacy.emp_upper_trg: pass
-- expect table:legacy.emp: pass
-- route trigger:legacy.emp_upper_trg: rules
-- dep: trigger:legacy.emp_upper_trg -> table:legacy.emp
-- test: {"id": "tg-001-a", "object": "trigger:legacy.emp_upper_trg", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 5, "ename": "KIRAN", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (5, 'kiran')"}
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
CREATE OR REPLACE TRIGGER emp_upper_trg
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  :NEW.ename := UPPER(:NEW.ename);
END;
/
