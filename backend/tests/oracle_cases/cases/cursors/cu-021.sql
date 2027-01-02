-- id: cu-021
-- category: cursors
-- title: Cursor expression CURSOR(SELECT ...) in an explicit cursor
-- why: A CURSOR(...) expression in the select list returns a nested REF cursor, fetched into a SYS_REFCURSOR.
-- why: Explicit and REF cursors have no rule (Gemini route); with Gemini off it is not converted.
-- expect function:legacy.nested_cursor_count: stop
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);

CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION nested_cursor_count(p_dummy IN NUMBER) RETURN NUMBER IS
  CURSOR c IS
    SELECT d.dept_id, CURSOR(SELECT e.ename FROM emp e WHERE e.dept_id = d.dept_id) FROM dept d;
  v_dept dept.dept_id%TYPE;
  rc     SYS_REFCURSOR;
  v      NUMBER := 0;
BEGIN
  OPEN c;
  LOOP
    FETCH c INTO v_dept, rc;
    EXIT WHEN c%NOTFOUND;
    v := v + 1;
    CLOSE rc;
  END LOOP;
  CLOSE c;
  RETURN v;
END nested_cursor_count;
/
