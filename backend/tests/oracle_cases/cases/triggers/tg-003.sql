-- id: tg-003
-- category: triggers
-- title: AFTER UPDATE OF salary writes a history row
-- why: Each salary change of a row writes one history row with the old and new salary (hist_id from a sequence,
-- why: changed_on SYSDATE: neither can be fixed in a test).
-- expect trigger:legacy.emp_salary_hist: convert
-- expect table:legacy.emp: pass
-- expect table:legacy.salary_hist: pass
-- expect sequence:legacy.salary_hist_seq: pass
-- dep: trigger:legacy.emp_salary_hist -> table:legacy.salary_hist
-- dep: trigger:legacy.emp_salary_hist -> sequence:legacy.salary_hist_seq
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);

CREATE TABLE salary_hist (
  hist_id     NUMBER(10)   PRIMARY KEY,
  emp_id      NUMBER(6),
  old_salary  NUMBER(10,2),
  new_salary  NUMBER(10,2),
  changed_on  DATE
);
CREATE SEQUENCE salary_hist_seq START WITH 1;
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_salary_hist
AFTER UPDATE OF salary ON emp
FOR EACH ROW
BEGIN
  INSERT INTO salary_hist (hist_id, emp_id, old_salary, new_salary, changed_on)
  VALUES (salary_hist_seq.NEXTVAL, :OLD.emp_id, :OLD.salary, :NEW.salary, SYSDATE);
END;
/
