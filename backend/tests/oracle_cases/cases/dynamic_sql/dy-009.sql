-- id: dy-009
-- category: dynamic_sql
-- title: The words EXECUTE IMMEDIATE only in a comment
-- why: Comments are masked before detection: the procedure has no dynamic SQL and is a plain UPDATE (rules).
-- expect procedure:legacy.plain_update: convert
-- expect table:legacy.emp: pass
-- route procedure:legacy.plain_update: rules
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
CREATE OR REPLACE PROCEDURE plain_update(p_id IN NUMBER) IS
BEGIN
  -- earlier versions used EXECUTE IMMEDIATE here; now a static statement
  UPDATE emp SET salary = salary + 1 WHERE emp_id = p_id;
END plain_update;
/
