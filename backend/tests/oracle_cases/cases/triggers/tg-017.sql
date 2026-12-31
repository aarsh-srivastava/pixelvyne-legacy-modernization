-- id: tg-017
-- category: triggers
-- title: Trigger created DISABLE
-- why: CREATE TRIGGER ... DISABLE creates a trigger that does not fire until enabled. An enabled PostgreSQL trigger
-- why: would change behaviour: must not pass silently.
-- expect trigger:legacy.emp_disabled_trg: not_pass
-- expect table:legacy.emp: pass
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
CREATE OR REPLACE TRIGGER emp_disabled_trg
BEFORE INSERT ON emp
FOR EACH ROW
DISABLE
BEGIN
  :NEW.ename := UPPER(:NEW.ename);
END;
/
