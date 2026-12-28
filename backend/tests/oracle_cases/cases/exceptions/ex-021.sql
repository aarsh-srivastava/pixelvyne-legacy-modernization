-- id: ex-021
-- category: exceptions
-- title: WHEN OTHERS THEN NULL around an UPDATE
-- why: A failing UPDATE inside WHEN OTHERS THEN NULL: the procedure succeeds and the statement's change is undone.
-- why: Supported constructs; no fixed answer is written (a reviewer must see the swallowed error).
-- expect procedure:legacy.quiet_update: convert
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
CREATE OR REPLACE PROCEDURE quiet_update(p_emp_id IN NUMBER, p_salary IN NUMBER) IS
BEGIN
  UPDATE emp SET salary = p_salary WHERE emp_id = p_emp_id;
EXCEPTION
  WHEN OTHERS THEN
    NULL;
END quiet_update;
/
