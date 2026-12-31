-- id: tg-029
-- category: triggers
-- title: ALTER TABLE ... DISABLE ALL TRIGGERS
-- why: The table's triggers exist but do not fire: inserting 'KIRAN' stores 'KIRAN' unchanged. An enabled copy
-- why: would store 'kiran'. The table needs a sign-off: it is changed by an ALTER TABLE that is read only in part (#79).
-- expect trigger:legacy.emp_lower_trg: not_pass
-- expect table:legacy.emp: not_pass
-- test: {"id": "tg-029-a", "object": "trigger:legacy.emp_lower_trg", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 5, "ename": "KIRAN", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (5, 'KIRAN')"}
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
CREATE OR REPLACE TRIGGER emp_lower_trg
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  :NEW.ename := LOWER(:NEW.ename);
END;
/
ALTER TABLE emp DISABLE ALL TRIGGERS;
