-- id: cu-016
-- category: cursors
-- title: ROWNUM = 1 without ORDER BY
-- why: ROWNUM outside the top-N pattern picks an arbitrary row: review (D5).
-- expect function:legacy.any_name: stop
-- expect table:legacy.emp: pass
-- route function:legacy.any_name: review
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
CREATE OR REPLACE FUNCTION any_name(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(40);
BEGIN
  SELECT ename INTO v FROM emp WHERE ROWNUM = 1;
  RETURN v;
END any_name;
/
