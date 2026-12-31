-- id: cu-006
-- category: cursors
-- title: SYS_REFCURSOR returned through an OUT parameter
-- why: A REF cursor has no rule and the harness cannot compare a cursor: Gemini route, not converted.
-- expect procedure:legacy.open_dept: stop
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
CREATE OR REPLACE PROCEDURE open_dept(p_dept IN NUMBER, p_rc OUT SYS_REFCURSOR) IS
BEGIN
  OPEN p_rc FOR SELECT emp_id, ename FROM emp WHERE dept_id = p_dept ORDER BY emp_id;
END open_dept;
/
