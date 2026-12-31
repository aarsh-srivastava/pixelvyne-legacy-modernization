-- id: tg-026
-- category: triggers
-- title: Weekend check with TO_CHAR in a statement trigger
-- why: TO_CHAR(SYSDATE, 'DY') depends on NLS_DATE_LANGUAGE, and TO_CHAR is not on the allow-list: fail closed.
-- expect trigger:legacy.no_weekend_changes: stop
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
CREATE OR REPLACE TRIGGER no_weekend_changes
BEFORE UPDATE ON emp
BEGIN
  IF TO_CHAR(SYSDATE, 'DY') IN ('SAT', 'SUN') THEN
    RAISE_APPLICATION_ERROR(-20003, 'No changes at weekends');
  END IF;
END;
/
