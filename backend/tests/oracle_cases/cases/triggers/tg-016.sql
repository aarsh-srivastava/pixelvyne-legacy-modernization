-- id: tg-016
-- category: triggers
-- title: Primary key from a sequence in a BEFORE INSERT trigger
-- why: :NEW.hist_id := salary_hist_seq.NEXTVAL; the first value of the new sequence is 1.
-- expect trigger:legacy.hist_pk: pass
-- expect table:legacy.salary_hist: pass
-- expect sequence:legacy.salary_hist_seq: pass
-- dep: trigger:legacy.hist_pk -> sequence:legacy.salary_hist_seq
-- test: {"id": "tg-016-a", "object": "trigger:legacy.hist_pk", "inputs": {}, "oracle": {"table_diffs": [{"table": "salary_hist", "inserted": [{"hist_id": 1, "emp_id": 3, "old_salary": null, "new_salary": null, "changed_on": null}]}]}, "action": "INSERT INTO salary_hist (emp_id) VALUES (3)"}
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
