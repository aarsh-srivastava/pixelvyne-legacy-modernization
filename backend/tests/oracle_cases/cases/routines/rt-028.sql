-- id: rt-028
-- category: routines
-- title: SQL%ROWCOUNT after an UPDATE
-- why: SQL% cursor attributes are recognised with no tested rule: review.
-- expect function:legacy.close_dept: stop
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
CREATE OR REPLACE FUNCTION close_dept(p_dept IN NUMBER) RETURN NUMBER IS
BEGIN
  UPDATE emp SET dept_id = NULL WHERE dept_id = p_dept;
  RETURN SQL%ROWCOUNT;
END close_dept;
/
