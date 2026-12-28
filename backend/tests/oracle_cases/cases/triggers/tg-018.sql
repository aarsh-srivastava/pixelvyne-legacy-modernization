-- id: tg-018
-- category: triggers
-- title: Trigger altered to DISABLE in a separate statement
-- why: ALTER TRIGGER ... DISABLE after the CREATE: the trigger exists but does not fire. Converting and enabling it
-- why: changes behaviour.
-- expect trigger:legacy.emp_off_trg: not_pass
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
CREATE OR REPLACE TRIGGER emp_off_trg
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  :NEW.ename := LOWER(:NEW.ename);
END;
/
ALTER TRIGGER emp_off_trg DISABLE;
