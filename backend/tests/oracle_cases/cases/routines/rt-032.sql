-- id: rt-032
-- category: routines
-- title: Procedure without parameters that deletes rows
-- why: DELETE with a WHERE clause on a date; the conversion is plain DML (supported). Its effect depends on
-- why: SYSDATE.
-- expect procedure:legacy.drop_stale: convert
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
CREATE OR REPLACE PROCEDURE drop_stale IS
BEGIN
  DELETE FROM emp WHERE hired_on < ADD_MONTHS(TRUNC(SYSDATE), -120);
END drop_stale;
/
