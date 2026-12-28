-- id: qn-022
-- category: quoted_names
-- title: Quoted column alias in a view
-- why: SELECT ename AS "Employee Name": the view exposes a case-sensitive column with a space. Code reading the
-- why: view must use that exact name; no safe rule.
-- expect table:legacy.emp: pass
-- expect view:legacy.emp_labels: not_pass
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
CREATE OR REPLACE VIEW emp_labels AS
  SELECT emp_id, ename AS "Employee Name" FROM emp;
