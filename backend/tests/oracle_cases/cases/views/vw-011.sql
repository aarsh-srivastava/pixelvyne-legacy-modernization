-- id: vw-011
-- category: views
-- title: View with WITH CHECK OPTION
-- why: WITH CHECK OPTION refuses inserts and updates through the view that the view could not see. No rule: must
-- why: not pass silently.
-- expect view:legacy.dept10_only: not_pass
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
CREATE OR REPLACE VIEW dept10_only AS
  SELECT emp_id, ename, dept_id FROM emp WHERE dept_id = 10
  WITH CHECK OPTION;
