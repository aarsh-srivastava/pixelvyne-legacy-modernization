-- id: dy-007
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE in a trigger
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect trigger:legacy.emp_dyn_trg: stop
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
CREATE OR REPLACE TRIGGER emp_dyn_trg
AFTER INSERT ON emp
FOR EACH ROW
BEGIN
  EXECUTE IMMEDIATE 'INSERT INTO emp_shadow VALUES (:1)' USING :NEW.emp_id;
END;
/
