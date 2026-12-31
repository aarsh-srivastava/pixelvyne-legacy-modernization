-- id: tg-009
-- category: triggers
-- title: Trigger raising RAISE_APPLICATION_ERROR
-- why: RAISE_APPLICATION_ERROR has no rule (Gemini route): not converted with Gemini off.
-- expect trigger:legacy.emp_no_cut: stop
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
CREATE OR REPLACE TRIGGER emp_no_cut
BEFORE UPDATE OF salary ON emp
FOR EACH ROW
BEGIN
  IF :NEW.salary < :OLD.salary THEN
    RAISE_APPLICATION_ERROR(-20002, 'Salary cuts are not allowed');
  END IF;
END;
/
