-- id: tg-014
-- category: triggers
-- title: REFERENCING NEW AS n OLD AS o
-- why: REFERENCING renames the correlation names; :n.salary is :NEW.salary. Same behaviour as tg-004 without WHEN:
-- why: every salary update stamps hired_on. PixelVyne has no rule for it yet and says so: a coverage gap, stopped
-- why: like every other missing rule.
-- expect trigger:legacy.emp_ref_names: stop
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
CREATE OR REPLACE TRIGGER emp_ref_names
BEFORE UPDATE OF salary ON emp
REFERENCING NEW AS n OLD AS o
FOR EACH ROW
BEGIN
  IF :n.salary <> :o.salary THEN
    :n.hired_on := DATE '2024-01-01';
  END IF;
END;
/
