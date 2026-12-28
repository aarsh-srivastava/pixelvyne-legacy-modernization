-- id: tg-003
-- category: triggers
-- title: AFTER UPDATE OF salary writes a history row
-- why: Each salary change of a row writes one history row with the old and new salary (hist_id is the new
-- why: sequence's first value, 1; changed_on holds the clock and is left out of the comparison).
-- expect trigger:legacy.emp_salary_hist: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.salary_hist: pass
-- expect sequence:legacy.salary_hist_seq: pass
-- dep: trigger:legacy.emp_salary_hist -> table:legacy.salary_hist
-- dep: trigger:legacy.emp_salary_hist -> sequence:legacy.salary_hist_seq
-- test: {"id": "tg-003-a", "object": "trigger:legacy.emp_salary_hist", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 3}, "before": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}, "after": {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 4000, "hired_on": null}}]}, {"table": "salary_hist", "inserted": [{"hist_id": 1, "emp_id": 3, "old_salary": 3900, "new_salary": 4000, "changed_on": null}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET salary = 4000 WHERE emp_id = 3", "masked": {"salary_hist": ["changed_on"]}}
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
