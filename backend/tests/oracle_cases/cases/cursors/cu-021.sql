-- id: cu-021
-- category: cursors
-- title: Cursor expression CURSOR(SELECT ...)
-- why: A CURSOR(...) expression in a query is a REF cursor: no rule.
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
  v NUMBER := 0;
  rc SYS_REFCURSOR;
BEGIN
  FOR r IN (SELECT d.dept_id, CURSOR(SELECT e.ename FROM emp e WHERE e.dept_id = d.dept_id) AS staff FROM dept d) LOOP
    v := v + 1;
  END LOOP;
  RETURN v;
END nested_cursor_count;
/
