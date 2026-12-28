-- id: tg-018
-- category: triggers
-- title: Trigger altered to DISABLE in a separate statement
-- why: ALTER TRIGGER ... DISABLE after the CREATE: the trigger exists but does not fire. So inserting 'KIRAN'
-- why: stores 'KIRAN' unchanged; an enabled copy of the trigger would store 'kiran'.
-- expect trigger:legacy.emp_off_trg: not_pass
-- expect table:legacy.emp: pass
-- test: {"id": "tg-018-a", "object": "trigger:legacy.emp_off_trg", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 5, "ename": "KIRAN", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (5, 'KIRAN')"}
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
CREATE OR REPLACE TRIGGER emp_off_trg
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  :NEW.ename := LOWER(:NEW.ename);
END;
/
ALTER TRIGGER emp_off_trg DISABLE;
