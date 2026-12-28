-- id: tg-016
-- category: triggers
-- title: Primary key from a sequence in a BEFORE INSERT trigger
-- why: :NEW.hist_id := salary_hist_seq.NEXTVAL; the id depends on the sequence state, so no fixed test.
-- expect trigger:legacy.hist_pk: convert
-- expect table:legacy.salary_hist: pass
-- expect sequence:legacy.salary_hist_seq: pass
-- dep: trigger:legacy.hist_pk -> sequence:legacy.salary_hist_seq
-- file: 01_tables.sql
CREATE TABLE salary_hist (
  hist_id     NUMBER(10)   PRIMARY KEY,
  emp_id      NUMBER(6),
  old_salary  NUMBER(10,2),
  new_salary  NUMBER(10,2),
  changed_on  DATE
);
CREATE SEQUENCE salary_hist_seq START WITH 1;
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER hist_pk
BEFORE INSERT ON salary_hist
FOR EACH ROW
BEGIN
  IF :NEW.hist_id IS NULL THEN
    :NEW.hist_id := salary_hist_seq.NEXTVAL;
  END IF;
END;
/
