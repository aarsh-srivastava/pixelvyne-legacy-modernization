-- id: tg-002
-- category: triggers
-- title: BEFORE INSERT trigger stamps SYSDATE
-- why: :NEW.hired_on := SYSDATE when not given. The value depends on the clock, so no fixed test: converted,
-- why: unproven.
-- expect trigger:legacy.emp_hire_stamp: convert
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
CREATE OR REPLACE TRIGGER emp_hire_stamp
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  IF :NEW.hired_on IS NULL THEN
    :NEW.hired_on := SYSDATE;
  END IF;
END;
/
