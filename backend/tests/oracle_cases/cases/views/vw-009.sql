-- id: vw-009
-- category: views
-- title: View over a view
-- why: staff_names reads well_paid2, which reads emp: both plain SQL, a chain of dependencies.
-- expect view:legacy.well_paid2: convert
-- expect view:legacy.staff_names: convert
-- expect table:legacy.emp: pass
-- dep: view:legacy.staff_names -> view:legacy.well_paid2
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_base.sql
CREATE OR REPLACE VIEW well_paid2 AS
  SELECT emp_id, ename FROM emp WHERE salary >= 4000;
-- file: 03_top.sql
CREATE OR REPLACE VIEW staff_names AS
  SELECT ename FROM well_paid2;
