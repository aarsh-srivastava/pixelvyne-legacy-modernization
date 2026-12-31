-- id: vw-016
-- category: views
-- title: View using ROWNUM
-- why: ROWNUM outside the top-N pattern: review (D5).
-- expect view:legacy.first_rows_v: stop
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
CREATE OR REPLACE VIEW first_rows_v AS
  SELECT emp_id, ROWNUM AS rn FROM emp;
