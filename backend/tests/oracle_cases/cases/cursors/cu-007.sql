-- id: cu-007
-- category: cursors
-- title: Function returning SYS_REFCURSOR
-- why: Returning a REF cursor: Gemini route, not converted with Gemini off.
-- expect function:legacy.emps_cursor: stop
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
CREATE OR REPLACE FUNCTION emps_cursor(p_min IN NUMBER) RETURN SYS_REFCURSOR IS
  rc SYS_REFCURSOR;
BEGIN
  OPEN rc FOR SELECT ename FROM emp WHERE salary >= p_min;
  RETURN rc;
END emps_cursor;
/
